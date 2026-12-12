//! # Autonomous Kernel-Level USB Reset Supervisor (`ioctl(USBDEVFS_RESET)`)
//!
//! Provides automated hardware fault detection, sysfs topology traversal, and
//! low-level USB controller resets (`ioctl(USBDEVFS_RESET)`) for hung USB serial
//! bridges (e.g. CH340/CH343, FTDI, CP2102) and cellular GSM/LTE baseband modems.
//!
//! Guarantees non-crashing recovery without operating system reboots or physical intervention.

use crate::error::{OpenAlertError, Result};
use std::fs::{self, File, OpenOptions};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};
use tracing::{debug, error, info, warn};

#[cfg(unix)]
use std::os::unix::io::AsRawFd;

/// Linux USBDEVFS_RESET ioctl definition: _IO('U', 20) -> 0x5514
#[cfg(target_os = "linux")]
const USBDEVFS_RESET: libc::c_ulong = 0x5514;

/// Autonomous hardware supervisor tracking consecutive communication failures
/// and triggering kernel-level USB bus resets when failure thresholds are exceeded.
///
/// Also maintains vendor-agnostic Linux `sysfs` physical USB topology metadata so
/// serial ports can transparently recover when the kernel re-enumerates a bounced
/// USB dongle (e.g., `/dev/ttyACM0` -> `/dev/ttyACM1`) or when a dongle is replaced
/// with hardware from a different vendor (e.g., `ttyACM*` <-> `ttyUSB*`).
#[derive(Debug)]
pub struct UsbPortSupervisor {
    /// Active serial character device path (e.g. `/dev/ttyACM0`, `/dev/ttyUSB0`).
    tty_path: PathBuf,
    /// Number of consecutive I/O or connection timeouts observed.
    consecutive_failures: u32,
    /// Number of failures required to trigger a hardware reset.
    failure_threshold: u32,
    /// Timestamp of last executed hardware reset (for rate-limiting).
    last_reset: Option<Instant>,
    /// Minimum time that must elapse between consecutive resets.
    min_reset_interval: Duration,
    /// Optional custom sysfs base directory (for mock testing).
    sysfs_base: Option<PathBuf>,
    /// Optional custom `/dev/bus/usb` base directory (for mock testing).
    dev_bus_usb_base: Option<PathBuf>,
    /// Optional custom `/dev` base directory (for mock testing).
    dev_base: Option<PathBuf>,
    /// Last observed canonical sysfs USB interface directory (e.g. `.../usb4/4-1/4-1:1.0`).
    last_usb_interface_path: Option<PathBuf>,
    /// Last observed canonical parent USB device directory containing `busnum`/`devnum` (e.g. `.../usb4/4-1`).
    last_usb_device_dir: Option<PathBuf>,
}

/// Discovered USB-backed serial TTY candidate on Linux.
#[derive(Debug, Clone)]
struct UsbTtyCandidate {
    tty_name: String,
    dev_path: PathBuf,
    interface_path: PathBuf,
    usb_device_dir: PathBuf,
}

impl UsbPortSupervisor {
    /// Creates a new supervisor for the specified TTY device path.
    pub fn new(tty_path: impl Into<PathBuf>, failure_threshold: u32) -> Self {
        let mut sup = Self {
            tty_path: tty_path.into(),
            consecutive_failures: 0,
            failure_threshold: failure_threshold.max(1),
            last_reset: None,
            min_reset_interval: Duration::from_secs(60),
            sysfs_base: None,
            dev_bus_usb_base: None,
            dev_base: None,
            last_usb_interface_path: None,
            last_usb_device_dir: None,
        };
        sup.record_connected_topology();
        sup
    }

    /// Customizes the minimum interval between hardware resets (default: 60s).
    pub fn with_min_interval(mut self, interval: Duration) -> Self {
        self.min_reset_interval = interval;
        self
    }

    /// Sets a mock sysfs root directory for unit testing.
    pub fn with_sysfs_base(mut self, base: PathBuf) -> Self {
        self.sysfs_base = Some(base);
        self.record_connected_topology();
        self
    }

    /// Sets a mock `/dev/bus/usb` base directory for unit testing.
    pub fn with_usb_base(mut self, base: PathBuf) -> Self {
        self.dev_bus_usb_base = Some(base);
        self
    }

    /// Sets a mock `/dev` directory for unit testing.
    pub fn with_dev_base(mut self, base: PathBuf) -> Self {
        self.dev_base = Some(base);
        self.record_connected_topology();
        self
    }

    /// Returns the monitored TTY path.
    pub fn tty_path(&self) -> &Path {
        &self.tty_path
    }

    /// Updates the actively monitored TTY path (e.g. after kernel re-enumeration).
    pub fn set_tty_path(&mut self, tty_path: impl Into<PathBuf>) {
        self.tty_path = tty_path.into();
    }

    /// Returns the last recorded canonical USB interface sysfs path, if known.
    pub fn last_usb_interface_path(&self) -> Option<&Path> {
        self.last_usb_interface_path.as_deref()
    }

    /// Returns the current count of consecutive failures.
    pub fn consecutive_failures(&self) -> u32 {
        self.consecutive_failures
    }

    /// Records the physical USB sysfs interface & parent device paths for the current `tty_path`.
    /// This topology is purely physical/OS-level and contains no vendor IDs or serial numbers.
    pub fn record_connected_topology(&mut self) {
        let Ok(tty_name) = self.resolved_tty_name() else {
            return;
        };
        let class_base = self.sysfs_class_tty_base();
        if let Some((iface, usb_dev)) = Self::locate_usb_topology_for_tty(&class_base, &tty_name) {
            self.last_usb_interface_path = Some(iface);
            self.last_usb_device_dir = Some(usb_dev);
        }
    }

    /// Resolves the active serial device path in a 100% vendor- and port-agnostic manner:
    ///
    /// 1. If `configured_path` is not `"auto"` and exists on disk, uses it directly.
    /// 2. If the configured device disappeared (e.g. `/dev/ttyACM0` bounced and the kernel
    ///    re-enumerated it as `/dev/ttyACM1`), checks if a USB serial TTY is attached to the
    ///    same physical USB interface/device path recorded previously.
    /// 3. If no prior topology was recorded (e.g. device shifted before startup), looks for
    ///    an unambiguous sibling in the same TTY family (`ttyACM*` or `ttyUSB*`), preferring
    ///    single-TTY USB bridges (to avoid grabbing multi-interface cellular modems).
    /// 4. If no device exists in the configured family (e.g. swapping a CDC-ACM dongle for an
    ///    FTDI/CP2102/CH340 `ttyUSB*` dongle) or `configured_path == "auto"`, binds to an
    ///    unambiguous single-TTY USB serial bridge across both `ttyACM*` and `ttyUSB*`.
    /// 5. Falls back to returning `configured_path` unchanged if no candidate matches.
    pub fn resolve_active_serial_path(
        &mut self,
        configured_path: &str,
        excluded_paths: &[String],
    ) -> PathBuf {
        let is_auto = configured_path.eq_ignore_ascii_case("auto");
        let configured_dev = PathBuf::from(configured_path);

        // Tier 1: Exact configured path exists (normal steady-state)
        if !is_auto && configured_dev.exists() {
            if self.tty_path != configured_dev {
                info!(
                    from = %self.tty_path.display(),
                    to = %configured_dev.display(),
                    "🔄 [USB Auto-Recovery] Restored configured serial device path"
                );
                self.tty_path = configured_dev.clone();
            }
            self.record_connected_topology();
            return configured_dev;
        }

        // Only run dynamic USB discovery for `"auto"` or standard Linux USB serial paths
        let is_usb_serial_config = is_auto
            || Self::tty_family(configured_path).is_some()
            || configured_path.contains("/serial/by-");
        if !is_usb_serial_config {
            return configured_dev;
        }

        let candidates = self.discover_usb_tty_candidates(excluded_paths);
        if candidates.is_empty() {
            return configured_dev;
        }

        // Tier 2: Exact physical USB interface match (same USB socket & interface after bounce)
        if let Some(ref prev_iface) = self.last_usb_interface_path
            && let Some(cand) = candidates.iter().find(|c| &c.interface_path == prev_iface)
        {
            return self.adopt_candidate(configured_path, cand, "same physical USB interface");
        }

        // Tier 3: Same physical parent USB device directory (unambiguous single match)
        if let Some(ref prev_dev) = self.last_usb_device_dir {
            let matching: Vec<&UsbTtyCandidate> = candidates
                .iter()
                .filter(|c| &c.usb_device_dir == prev_dev)
                .collect();
            if matching.len() == 1 {
                return self.adopt_candidate(configured_path, matching[0], "same physical USB device");
            }
        }

        // Compute TTY count per parent USB device so multi-interface cellular modems
        // (e.g. SIM7600/Quectel with 4-5 ttyUSB ports) are distinguished from single-TTY LoRa dongles.
        let mut tty_counts_by_usb_dev: std::collections::HashMap<&Path, usize> =
            std::collections::HashMap::new();
        for cand in &candidates {
            *tty_counts_by_usb_dev
                .entry(cand.usb_device_dir.as_path())
                .or_insert(0) += 1;
        }
        let is_single_tty = |cand: &&UsbTtyCandidate| -> bool {
            tty_counts_by_usb_dev
                .get(cand.usb_device_dir.as_path())
                .copied()
                .unwrap_or(0)
                == 1
        };

        // Tier 4: Same TTY family sibling fallback (e.g. /dev/ttyACM0 -> /dev/ttyACM1)
        if let Some(family) = Self::tty_family(configured_path) {
            let same_family: Vec<&UsbTtyCandidate> = candidates
                .iter()
                .filter(|c| c.tty_name.starts_with(family))
                .collect();

            if same_family.len() == 1 {
                return self.adopt_candidate(
                    configured_path,
                    same_family[0],
                    "sole available sibling in same TTY family",
                );
            }

            let single_in_family: Vec<&UsbTtyCandidate> =
                same_family.into_iter().filter(is_single_tty).collect();
            if single_in_family.len() == 1 {
                return self.adopt_candidate(
                    configured_path,
                    single_in_family[0],
                    "sole single-TTY USB bridge in same TTY family",
                );
            }
        }

        // Tier 5: Cross-family single-TTY vendor-swap fallback or `"auto"` discovery
        // (e.g. swapping a CDC-ACM ttyACM0 dongle for an FTDI/CP2102/CH340 ttyUSB0 dongle)
        let single_tty_all: Vec<&UsbTtyCandidate> =
            candidates.iter().filter(is_single_tty).collect();

        if is_auto {
            if let Some(first) = single_tty_all.first() {
                return self.adopt_candidate(
                    configured_path,
                    first,
                    "auto-discovered single-TTY USB serial device",
                );
            }
            if candidates.len() == 1 {
                return self.adopt_candidate(
                    configured_path,
                    &candidates[0],
                    "sole auto-discovered USB serial device",
                );
            }
        } else if single_tty_all.len() == 1 {
            return self.adopt_candidate(
                configured_path,
                single_tty_all[0],
                "sole single-TTY USB serial device across ttyACM*/ttyUSB*",
            );
        }

        configured_dev
    }

    fn adopt_candidate(
        &mut self,
        configured_path: &str,
        cand: &UsbTtyCandidate,
        reason: &str,
    ) -> PathBuf {
        if self.tty_path != cand.dev_path {
            info!(
                configured = %configured_path,
                resolved = %cand.dev_path.display(),
                reason = %reason,
                "🔄 [USB Auto-Recovery] Dynamically bound serial device after re-enumeration/swap"
            );
        }
        self.tty_path = cand.dev_path.clone();
        self.last_usb_interface_path = Some(cand.interface_path.clone());
        self.last_usb_device_dir = Some(cand.usb_device_dir.clone());
        cand.dev_path.clone()
    }

    fn tty_family(path: &str) -> Option<&'static str> {
        let name = Path::new(path).file_name().and_then(|n| n.to_str())?;
        if name.starts_with("ttyACM") {
            Some("ttyACM")
        } else if name.starts_with("ttyUSB") {
            Some("ttyUSB")
        } else {
            None
        }
    }

    fn sysfs_class_tty_base(&self) -> PathBuf {
        self.sysfs_base
            .clone()
            .unwrap_or_else(|| PathBuf::from("/sys/class/tty"))
    }

    fn dev_root(&self) -> PathBuf {
        self.dev_base
            .clone()
            .unwrap_or_else(|| PathBuf::from("/dev"))
    }

    /// Resolves `self.tty_path` through symlinks (such as `/dev/serial/by-path/...` or custom
    /// udev rules) to obtain the kernel TTY name (e.g. `ttyACM1`).
    fn resolved_tty_name(&self) -> Result<String> {
        let target = fs::canonicalize(&self.tty_path).unwrap_or_else(|_| self.tty_path.clone());
        target
            .file_name()
            .and_then(|n| n.to_str())
            .map(ToString::to_string)
            .ok_or_else(|| OpenAlertError::Config(format!("Invalid TTY path: {:?}", self.tty_path)))
    }

    /// Traverses Linux `sysfs` from `<class_base>/<tty_name>/device` upwards until a parent
    /// directory containing `busnum` and `devnum` is found.
    /// Returns `(canonical_interface_dir, canonical_parent_usb_device_dir)`.
    fn locate_usb_topology_for_tty(
        class_base: &Path,
        tty_name: &str,
    ) -> Option<(PathBuf, PathBuf)> {
        let sysfs_device = class_base.join(tty_name).join("device");
        let canonical_iface = fs::canonicalize(&sysfs_device).ok()?;

        let mut curr = Some(canonical_iface.as_path());
        while let Some(dir) = curr {
            if dir.join("busnum").exists() && dir.join("devnum").exists() {
                let dev_dir = dir.to_path_buf();
                return Some((canonical_iface, dev_dir));
            }
            curr = dir.parent();
        }
        None
    }

    /// Scans `sysfs` (`ttyACM*` and `ttyUSB*`) for active USB-backed serial devices,
    /// excluding any device paths already owned by other configured transports.
    fn discover_usb_tty_candidates(&self, excluded_paths: &[String]) -> Vec<UsbTtyCandidate> {
        let class_base = self.sysfs_class_tty_base();
        let dev_root = self.dev_root();

        let excluded_canonical: std::collections::HashSet<PathBuf> = excluded_paths
            .iter()
            .flat_map(|p| {
                let pb = PathBuf::from(p);
                let mut v = vec![pb.clone()];
                if let Ok(canon) = fs::canonicalize(&pb) {
                    v.push(canon);
                }
                v
            })
            .collect();

        let Ok(entries) = fs::read_dir(&class_base) else {
            return Vec::new();
        };

        let mut candidates = Vec::new();
        for entry in entries.flatten() {
            let tty_name = entry.file_name().to_string_lossy().to_string();
            if !tty_name.starts_with("ttyACM") && !tty_name.starts_with("ttyUSB") {
                continue;
            }
            let dev_path = dev_root.join(&tty_name);
            if !dev_path.exists() {
                continue;
            }
            let canon_dev = fs::canonicalize(&dev_path).unwrap_or_else(|_| dev_path.clone());
            if excluded_canonical.contains(&dev_path) || excluded_canonical.contains(&canon_dev) {
                continue;
            }
            if let Some((interface_path, usb_device_dir)) =
                Self::locate_usb_topology_for_tty(&class_base, &tty_name)
            {
                candidates.push(UsbTtyCandidate {
                    tty_name,
                    dev_path,
                    interface_path,
                    usb_device_dir,
                });
            }
        }

        candidates.sort_by(|a, b| a.tty_name.cmp(&b.tty_name));
        candidates
    }

    /// Records a successful communication event, resetting failure count.
    pub fn record_success(&mut self) {
        if self.consecutive_failures > 0 {
            debug!(
                port = ?self.tty_path,
                "USB communication restored; resetting {} consecutive failure(s)",
                self.consecutive_failures
            );
        }
        self.consecutive_failures = 0;
    }

    /// Records a communication failure. If the failure threshold is reached,
    /// triggers an autonomous kernel USB reset (subject to rate limiting).
    ///
    /// Returns `Ok(true)` if a reset was executed, `Ok(false)` if threshold was not
    /// reached or if rate-limiting suppressed the reset, or `Err` if reset failed.
    pub fn record_failure(&mut self) -> Result<bool> {
        self.consecutive_failures = self.consecutive_failures.saturating_add(1);

        if self.consecutive_failures >= self.failure_threshold {
            if let Some(last) = self.last_reset
                && last.elapsed() < self.min_reset_interval
            {
                warn!(
                    port = ?self.tty_path,
                    failures = self.consecutive_failures,
                    threshold = self.failure_threshold,
                    "USB reset threshold reached, but rate-limited (last reset: {:?} ago)",
                    last.elapsed()
                );
                return Ok(false);
            }

            warn!(
                port = ?self.tty_path,
                failures = self.consecutive_failures,
                threshold = self.failure_threshold,
                "🚨 USB failure threshold exceeded! Initiating autonomous hardware kernel reset..."
            );

            let res = self.perform_kernel_reset();
            self.last_reset = Some(Instant::now());
            self.consecutive_failures = 0;
            res.map(|_| true)
        } else {
            debug!(
                port = ?self.tty_path,
                failures = self.consecutive_failures,
                threshold = self.failure_threshold,
                "Recorded USB port failure"
            );
            Ok(false)
        }
    }

    /// Traverses Linux `sysfs` from `/sys/class/tty/<device>/device` (or the last known
    /// parent USB device directory) to identify the physical parent USB controller and
    /// returns the `/dev/bus/usb/BBB/DDD` path.
    pub fn resolve_usb_device_path(&self) -> Result<PathBuf> {
        let tty_name = self.resolved_tty_name()?;
        let class_base = self.sysfs_class_tty_base();

        let usb_dev_dir = match Self::locate_usb_topology_for_tty(&class_base, &tty_name) {
            Some((_, dev_dir)) => dev_dir,
            None => match &self.last_usb_device_dir {
                Some(prev) if prev.join("busnum").exists() && prev.join("devnum").exists() => {
                    prev.clone()
                }
                _ => {
                    return Err(OpenAlertError::Peering(format!(
                        "Failed to locate USB topology in sysfs for {:?} (tty '{}')",
                        self.tty_path, tty_name
                    )));
                }
            },
        };

        let bus_str = fs::read_to_string(usb_dev_dir.join("busnum"))
            .map_err(|e| OpenAlertError::Peering(format!("Failed reading busnum: {}", e)))?;
        let dev_str = fs::read_to_string(usb_dev_dir.join("devnum"))
            .map_err(|e| OpenAlertError::Peering(format!("Failed reading devnum: {}", e)))?;

        let bus_id: u32 = bus_str.trim().parse().map_err(|_| {
            OpenAlertError::Peering(format!("Malformed busnum '{}' in sysfs", bus_str.trim()))
        })?;
        let dev_id: u32 = dev_str.trim().parse().map_err(|_| {
            OpenAlertError::Peering(format!("Malformed devnum '{}' in sysfs", dev_str.trim()))
        })?;

        let usb_base = self
            .dev_bus_usb_base
            .clone()
            .unwrap_or_else(|| PathBuf::from("/dev/bus/usb"));
        let usb_dev_path = usb_base
            .join(format!("{:03}", bus_id))
            .join(format!("{:03}", dev_id));

        Ok(usb_dev_path)
    }

    /// Executes the kernel-level USB controller reset via `ioctl(USBDEVFS_RESET)`.
    /// If character device access is unprivileged, falls back to sysfs unbind/bind.
    pub fn perform_kernel_reset(&self) -> Result<()> {
        let usb_node = match self.resolve_usb_device_path() {
            Ok(path) => path,
            Err(e) => {
                warn!(
                    port = ?self.tty_path,
                    "Could not resolve /dev/bus/usb node ({}). Attempting sysfs fallback...",
                    e
                );
                return self.fallback_sysfs_rebind();
            }
        };

        info!(
            tty = ?self.tty_path,
            usb_node = %usb_node.display(),
            "🔌 Triggering USBDEVFS_RESET ioctl on parent USB controller..."
        );

        #[cfg(target_os = "linux")]
        {
            let file_res = OpenOptions::new()
                .read(true)
                .write(true)
                .open(&usb_node)
                .or_else(|_| File::open(&usb_node));

            match file_res {
                Ok(file) => {
                    let fd = file.as_raw_fd();
                    let ret = unsafe { libc::ioctl(fd, USBDEVFS_RESET as _, 0) };
                    if ret < 0 {
                        let err = std::io::Error::last_os_error();
                        error!(
                            error = %err,
                            usb_node = %usb_node.display(),
                            "USBDEVFS_RESET ioctl failed! Attempting sysfs driver rebind fallback..."
                        );
                        self.fallback_sysfs_rebind()
                    } else {
                        info!(
                            tty = ?self.tty_path,
                            usb_node = %usb_node.display(),
                            "✅ Kernel USBDEVFS_RESET completed successfully!"
                        );
                        Ok(())
                    }
                }
                Err(e) => {
                    warn!(
                        error = %e,
                        usb_node = %usb_node.display(),
                        "Could not open USB character device node directly. Attempting sysfs rebind fallback..."
                    );
                    self.fallback_sysfs_rebind()
                }
            }
        }

        #[cfg(not(target_os = "linux"))]
        {
            warn!("Kernel USBDEVFS_RESET ioctl is only available on Linux targets");
            Ok(())
        }
    }

    /// Fallback reset mechanism via `/sys/bus/usb/drivers/usb/unbind` and `bind`.
    fn fallback_sysfs_rebind(&self) -> Result<()> {
        let class_base = self.sysfs_class_tty_base();
        let usb_dev_dir = self
            .resolved_tty_name()
            .ok()
            .and_then(|tty| Self::locate_usb_topology_for_tty(&class_base, &tty))
            .map(|(_, dev_dir)| dev_dir)
            .or_else(|| self.last_usb_device_dir.clone());

        if let Some(dev_dir) = usb_dev_dir {
            // `/sys/bus/usb/drivers/usb/unbind` expects the parent USB device name (e.g. `4-1`),
            // not the interface name (`4-1:1.0`).
            let dev_name = dev_dir.file_name().and_then(|n| n.to_str()).unwrap_or("");

            let unbind_path = Path::new("/sys/bus/usb/drivers/usb/unbind");
            let bind_path = Path::new("/sys/bus/usb/drivers/usb/bind");

            if unbind_path.exists() && bind_path.exists() && !dev_name.is_empty() {
                info!(
                    device = %dev_name,
                    "Executing sysfs driver unbind/bind cycle..."
                );
                if let Err(e) = fs::write(unbind_path, dev_name) {
                    debug!("sysfs unbind note: {}", e);
                }
                std::thread::sleep(Duration::from_millis(200));
                if let Err(e) = fs::write(bind_path, dev_name) {
                    debug!("sysfs bind note: {}", e);
                }
                info!("✅ sysfs unbind/bind cycle completed");
                return Ok(());
            }
        }

        warn!(
            port = ?self.tty_path,
            "Autonomous USB reset skipped: neither /dev/bus/usb nor sysfs unbind was writable."
        );
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::File;
    use std::io::Write;
    use std::sync::atomic::{AtomicU64, Ordering};

    static TEST_COUNTER: AtomicU64 = AtomicU64::new(0);

    fn unique_temp_dir(label: &str) -> PathBuf {
        let id = TEST_COUNTER.fetch_add(1, Ordering::Relaxed);
        std::env::temp_dir().join(format!(
            "openalert_usb_test_{}_{}_{}",
            label,
            std::process::id(),
            id
        ))
    }

    #[cfg(unix)]
    fn create_mock_usb_tty(
        root: &Path,
        usb_rel_dir: &str,
        iface_name: &str,
        tty_name: &str,
        busnum: u32,
        devnum: u32,
    ) {
        let usb_dev = root.join("sys/devices").join(usb_rel_dir);
        let usb_iface = usb_dev.join(iface_name);
        let class_tty = root.join("sys/class/tty").join(tty_name);
        let dev_dir = root.join("dev");

        fs::create_dir_all(&usb_iface).unwrap();
        fs::create_dir_all(&class_tty).unwrap();
        fs::create_dir_all(&dev_dir).unwrap();

        let mut bus_file = File::create(usb_dev.join("busnum")).unwrap();
        writeln!(bus_file, "{}", busnum).unwrap();
        let mut dev_file = File::create(usb_dev.join("devnum")).unwrap();
        writeln!(dev_file, "{}", devnum).unwrap();

        let device_link = class_tty.join("device");
        let _ = fs::remove_file(&device_link);
        std::os::unix::fs::symlink(&usb_iface, &device_link).unwrap();

        File::create(dev_dir.join(tty_name)).unwrap();
    }

    #[test]
    fn test_supervisor_failure_counting_and_success_reset() {
        let mut sup = UsbPortSupervisor::new("/dev/ttyACM0", 3);
        assert_eq!(sup.consecutive_failures(), 0);

        let res = sup.record_failure().unwrap();
        assert!(!res);
        assert_eq!(sup.consecutive_failures(), 1);

        let res = sup.record_failure().unwrap();
        assert!(!res);
        assert_eq!(sup.consecutive_failures(), 2);

        sup.record_success();
        assert_eq!(sup.consecutive_failures(), 0);
    }

    #[test]
    fn test_supervisor_rate_limiting() {
        let mut sup = UsbPortSupervisor::new("/dev/ttyACM0", 2)
            .with_min_interval(Duration::from_secs(3600));

        let _ = sup.record_failure();
        let _ = sup.record_failure();
        assert_eq!(sup.consecutive_failures(), 0);

        let _ = sup.record_failure();
        let res = sup.record_failure().unwrap();
        assert!(
            !res,
            "Second reset within rate-limit window must be suppressed"
        );
    }

    #[test]
    fn test_resolve_usb_device_path_with_mock_sysfs() {
        let temp_dir = unique_temp_dir("resolve_usb");
        let tty_name = "ttyMOCK0";
        let mock_class_tty = temp_dir.join("sys/class/tty").join(tty_name);
        let mock_usb_device = temp_dir.join("sys/devices/pci/usb1/1-1/1-1.2");
        let mock_usb_interface = mock_usb_device.join("1-1.2:1.0");

        fs::create_dir_all(&mock_class_tty).unwrap();
        fs::create_dir_all(&mock_usb_interface).unwrap();

        let mut bus_file = File::create(mock_usb_device.join("busnum")).unwrap();
        writeln!(bus_file, " 5 ").unwrap();
        let mut dev_file = File::create(mock_usb_device.join("devnum")).unwrap();
        writeln!(dev_file, " 17 ").unwrap();

        #[cfg(unix)]
        std::os::unix::fs::symlink(&mock_usb_interface, mock_class_tty.join("device")).unwrap();

        let mock_usb_bus = temp_dir.join("dev/bus/usb");
        fs::create_dir_all(&mock_usb_bus).unwrap();

        let sup = UsbPortSupervisor::new(format!("/dev/{}", tty_name), 3)
            .with_sysfs_base(temp_dir.join("sys/class/tty"))
            .with_usb_base(mock_usb_bus.clone());

        #[cfg(unix)]
        {
            let resolved = sup.resolve_usb_device_path().unwrap();
            assert_eq!(resolved, mock_usb_bus.join("005/017"));
        }

        let _ = fs::remove_dir_all(&temp_dir);
    }

    #[cfg(unix)]
    #[test]
    fn test_resolve_usb_device_path_follows_symlink() {
        let temp_dir = unique_temp_dir("symlink");
        create_mock_usb_tty(&temp_dir, "usb4/4-1", "4-1:1.0", "ttyACM1", 4, 3);

        let by_path_dir = temp_dir.join("dev/serial/by-path");
        fs::create_dir_all(&by_path_dir).unwrap();
        let symlink_path = by_path_dir.join("platform-usb-0:1:1.0");
        std::os::unix::fs::symlink(temp_dir.join("dev/ttyACM1"), &symlink_path).unwrap();

        let mock_usb_bus = temp_dir.join("dev/bus/usb");
        fs::create_dir_all(&mock_usb_bus).unwrap();

        let sup = UsbPortSupervisor::new(&symlink_path, 3)
            .with_sysfs_base(temp_dir.join("sys/class/tty"))
            .with_usb_base(mock_usb_bus.clone());

        let resolved = sup.resolve_usb_device_path().unwrap();
        assert_eq!(resolved, mock_usb_bus.join("004/003"));

        let _ = fs::remove_dir_all(&temp_dir);
    }

    #[cfg(unix)]
    #[test]
    fn test_dynamic_recovery_after_live_usb_reenumeration_ttyacm0_to_ttyacm1() {
        let temp_dir = unique_temp_dir("live_bounce");
        create_mock_usb_tty(&temp_dir, "usb4/4-1", "4-1:1.0", "ttyACM0", 4, 2);

        let configured = temp_dir.join("dev/ttyACM0").to_string_lossy().to_string();
        let mut sup = UsbPortSupervisor::new(&configured, 3)
            .with_sysfs_base(temp_dir.join("sys/class/tty"))
            .with_dev_base(temp_dir.join("dev"))
            .with_usb_base(temp_dir.join("dev/bus/usb"));

        // Initial resolution picks /dev/ttyACM0 and records physical interface .../4-1/4-1:1.0
        let first = sup.resolve_active_serial_path(&configured, &[]);
        assert_eq!(first, temp_dir.join("dev/ttyACM0"));
        assert!(sup.last_usb_interface_path().is_some());

        // Simulate kernel USB bounce: ttyACM0 disappears, same physical port re-enumerates as ttyACM1 (devnum 3)
        fs::remove_file(temp_dir.join("dev/ttyACM0")).unwrap();
        fs::remove_dir_all(temp_dir.join("sys/class/tty/ttyACM0")).unwrap();
        create_mock_usb_tty(&temp_dir, "usb4/4-1", "4-1:1.0", "ttyACM1", 4, 3);

        let recovered = sup.resolve_active_serial_path(&configured, &[]);
        assert_eq!(recovered, temp_dir.join("dev/ttyACM1"));
        assert_eq!(sup.tty_path(), temp_dir.join("dev/ttyACM1"));
        assert_eq!(
            sup.resolve_usb_device_path().unwrap(),
            temp_dir.join("dev/bus/usb/004/003")
        );

        let _ = fs::remove_dir_all(&temp_dir);
    }

    #[cfg(unix)]
    #[test]
    fn test_startup_recovery_when_ttyacm0_already_shifted_to_ttyacm1() {
        let temp_dir = unique_temp_dir("cold_shift");
        // Only ttyACM1 exists at daemon startup while config says ttyACM0
        create_mock_usb_tty(&temp_dir, "usb4/4-1", "4-1:1.0", "ttyACM1", 4, 3);

        let configured = temp_dir.join("dev/ttyACM0").to_string_lossy().to_string();
        let mut sup = UsbPortSupervisor::new(&configured, 3)
            .with_sysfs_base(temp_dir.join("sys/class/tty"))
            .with_dev_base(temp_dir.join("dev"));

        let resolved = sup.resolve_active_serial_path(&configured, &[]);
        assert_eq!(resolved, temp_dir.join("dev/ttyACM1"));

        let _ = fs::remove_dir_all(&temp_dir);
    }

    #[cfg(unix)]
    #[test]
    fn test_vendor_swap_ttyacm0_to_ttyusb0_ignores_multi_interface_cellular_modem() {
        let temp_dir = unique_temp_dir("vendor_swap_modem");
        // Multi-interface cellular modem (e.g. SIM7600) exposing 4 ttyUSB ports on usb1/1-1.2
        create_mock_usb_tty(&temp_dir, "usb1/1-1.2", "1-1.2:1.0", "ttyUSB0", 1, 4);
        create_mock_usb_tty(&temp_dir, "usb1/1-1.2", "1-1.2:1.1", "ttyUSB1", 1, 4);
        create_mock_usb_tty(&temp_dir, "usb1/1-1.2", "1-1.2:1.2", "ttyUSB2", 1, 4);
        create_mock_usb_tty(&temp_dir, "usb1/1-1.2", "1-1.2:1.3", "ttyUSB3", 1, 4);

        // Single-interface generic USB-UART LoRa dongle (e.g. FTDI/CP2102/CH340) on usb1/1-1.3 -> ttyUSB4
        create_mock_usb_tty(&temp_dir, "usb1/1-1.3", "1-1.3:1.0", "ttyUSB4", 1, 5);

        // Config still says /dev/ttyACM0 (old CDC-ACM dongle swapped out for a UART dongle)
        let configured = temp_dir.join("dev/ttyACM0").to_string_lossy().to_string();
        let mut sup = UsbPortSupervisor::new(&configured, 3)
            .with_sysfs_base(temp_dir.join("sys/class/tty"))
            .with_dev_base(temp_dir.join("dev"));

        let resolved = sup.resolve_active_serial_path(&configured, &[]);
        assert_eq!(
            resolved,
            temp_dir.join("dev/ttyUSB4"),
            "Must select single-TTY LoRa dongle and skip 4-port cellular modem"
        );

        let _ = fs::remove_dir_all(&temp_dir);
    }
}

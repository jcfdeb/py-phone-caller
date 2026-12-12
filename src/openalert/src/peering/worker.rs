//! # Per-Peer Actor Tasks & Link-Aware Delivery Workers
//!
//! Implements independent Tokio worker tasks for each remote peer:
//! - **Profile A (LoRa):** Proactive jittered bursts ($N \le 3$) without ACKs (1% duty cycle).
//! - **Profile B (LAN/VPN):** Stop-and-wait ARQ with exponential backoff and full jitter.
//! - **Asymmetric Circuit Breaker & SQLite Spool Draining:** Automatic fault isolation and FIFO recovery.

use crate::config::{PeeringLinkType, PeeringNodeConfig};
use crate::engine::AlertEngine;
use crate::error::Result;
use crate::models::{Alert, PeerDiagnostics};
use crate::peering::circuit_breaker::{CircuitState, PeeringCircuitBreaker};
use crate::peering::crypto::encrypt_datagram;
use crate::peering::lora::{LoraDutyCycleLimiter, LoraModulation, slip_encode};
use crate::peering::wire::{
    AlertPacket, FLAG_ACK_REQ, FLAG_CANARY, FLAG_FAILOVER, FLAG_SPOOLED, PeeringPacket,
};
use crate::storage::Storage;
use rand::Rng;
use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;
use tokio::net::UdpSocket;
use tokio::sync::{Mutex, RwLock, mpsc, oneshot};
use tokio::time::sleep;
use tracing::{debug, error, info, warn};

/// Inbound request to route an alert to a specific peer.
#[derive(Debug, Clone)]
pub struct OutboundAlertRequest {
    pub alert: Alert,
    pub is_failover: bool,
}

/// Shared registry of in-flight ARQ acknowledgment waiters keyed by alert fingerprint.
pub type AckWaiters = Arc<Mutex<HashMap<u64, oneshot::Sender<()>>>>;

/// Actor handle for dispatching alerts to a peer worker task.
#[derive(Clone)]
pub struct PeerWorkerHandle {
    name: String,
    node: PeeringNodeConfig,
    tx: mpsc::Sender<OutboundAlertRequest>,
    cb: Arc<RwLock<PeeringCircuitBreaker>>,
}

impl PeerWorkerHandle {
    pub fn name(&self) -> &str {
        &self.name
    }

    pub fn node_config(&self) -> &PeeringNodeConfig {
        &self.node
    }

    /// Manually resets this peer's circuit breaker to CLOSED.
    pub async fn reset_circuit_breaker(&self) {
        self.cb.write().await.reset();
    }

    /// Retrieves real-time diagnostic status for this peer worker.
    pub async fn get_diagnostics(&self, storage: Option<&Storage>) -> PeerDiagnostics {
        let cb = self.cb.read().await;
        let spooled_count = if let Some(s) = storage {
            s.get_peer_spool_count(&self.name).await.unwrap_or(0)
        } else {
            0
        };
        PeerDiagnostics {
            name: self.name.clone(),
            addr: self.node.addr.clone(),
            link_type: format!("{:?}", self.node.link_type).to_lowercase(),
            circuit_state: cb.state(),
            consecutive_failures: cb.consecutive_failures(),
            spooled_count,
            last_seen_seconds_ago: None,
            rssi_dbm: None,
            snr_db: None,
            rf_penalty: None,
        }
    }

    pub async fn dispatch(&self, req: OutboundAlertRequest) -> Result<()> {
        let _ = self.tx.send(req).await;
        Ok(())
    }
}

/// Spawns a dedicated actor worker task for a configured peer.
#[allow(clippy::too_many_arguments)]
pub fn spawn_peer_worker(
    node: PeeringNodeConfig,
    key: [u8; 32],
    socket: Arc<UdpSocket>,
    ack_waiters: AckWaiters,
    storage: Option<Arc<Storage>>,
    default_max_ip_retries: u32,
    default_base_timeout_ms: u64,
    default_max_timeout_ms: u64,
    default_failure_threshold: u32,
    default_base_cooldown_secs: u64,
    default_max_cooldown_secs: u64,
    default_canary_timeout_ms: u64,
    lora_transmitters: Arc<HashMap<String, mpsc::Sender<Vec<u8>>>>,
    engine: Arc<RwLock<Option<Arc<AlertEngine>>>>,
) -> PeerWorkerHandle {
    let (tx, rx) = mpsc::channel::<OutboundAlertRequest>(128);
    let name = node.name.clone();

    let link_type = node.link_type;
    let failure_threshold = node.failure_threshold.unwrap_or(default_failure_threshold);
    let base_cooldown_secs = node
        .base_cooldown_secs
        .unwrap_or(default_base_cooldown_secs);
    let max_cooldown_secs = default_max_cooldown_secs;
    let canary_timeout_ms = default_canary_timeout_ms;

    let max_ip_retries = node.max_ip_retries.unwrap_or(default_max_ip_retries);
    let base_timeout_ms = node.base_timeout_ms.unwrap_or(default_base_timeout_ms);
    let max_timeout_ms = default_max_timeout_ms;

    let cb = Arc::new(RwLock::new(PeeringCircuitBreaker::new(
        name.clone(),
        link_type,
        failure_threshold,
        base_cooldown_secs,
        max_cooldown_secs,
        canary_timeout_ms,
    )));

    let duty_fraction = node.duty_cycle_percent.unwrap_or(1.0) / 100.0;
    let lora_limiter = Arc::new(Mutex::new(LoraDutyCycleLimiter::new(duty_fraction)));

    let worker = PeerWorker {
        node: node.clone(),
        key,
        socket,
        ack_waiters,
        storage,
        rx,
        max_ip_retries,
        base_timeout_ms,
        max_timeout_ms,
        cb: cb.clone(),
        lora_limiter,
        lora_transmitters,
        engine,
    };

    tokio::spawn(async move {
        worker.run().await;
    });

    PeerWorkerHandle { name, node, tx, cb }
}

struct PeerWorker {
    node: PeeringNodeConfig,
    key: [u8; 32],
    socket: Arc<UdpSocket>,
    ack_waiters: AckWaiters,
    storage: Option<Arc<Storage>>,
    rx: mpsc::Receiver<OutboundAlertRequest>,
    max_ip_retries: u32,
    base_timeout_ms: u64,
    max_timeout_ms: u64,
    cb: Arc<RwLock<PeeringCircuitBreaker>>,
    lora_limiter: Arc<Mutex<LoraDutyCycleLimiter>>,
    lora_transmitters: Arc<HashMap<String, mpsc::Sender<Vec<u8>>>>,
    engine: Arc<RwLock<Option<Arc<AlertEngine>>>>,
}

impl PeerWorker {
    async fn notify_bitchat_delivery(
        &self,
        alert_id: &str,
        link_label: &str,
        attempt: u32,
        max_attempts: u32,
    ) {
        if !alert_id.starts_with("bitchat-") {
            return;
        }
        let eng_opt = self.engine.read().await.clone();
        if let Some(eng) = eng_opt
            && let Some(bitchat) = eng.bitchat_service().await
        {
            bitchat
                .notify_upstream_delivery(alert_id, &self.node.name, link_label, attempt, max_attempts)
                .await;
        }
    }

    async fn resolve_target_addr(&self) -> Option<SocketAddr> {
        if let Ok(addr) = self.node.addr.parse::<SocketAddr>() {
            return Some(addr);
        }
        match tokio::net::lookup_host(&self.node.addr).await {
            Ok(mut addrs) => addrs.next(),
            Err(_) => None,
        }
    }

    async fn run(mut self) {
        let mut resolved = None;
        for _ in 0..10 {
            if let Some(addr) = self.resolve_target_addr().await {
                resolved = Some(addr);
                break;
            }
            tokio::time::sleep(Duration::from_millis(500)).await;
        }

        let target_addr: SocketAddr = match resolved {
            Some(addr) => addr,
            None => {
                error!(
                    "❌ Peering node '{}' could not resolve address '{}'",
                    self.node.name, self.node.addr
                );
                return;
            }
        };

        info!(
            "🚀 Initialized Peering Worker for '{}' [{:?}] -> {}",
            self.node.name, self.node.link_type, target_addr
        );

        // Periodic maintenance timer for Half-Open canary probes and spool drainage
        let mut maintenance_interval = tokio::time::interval(Duration::from_secs(5));

        loop {
            tokio::select! {
                Some(req) = self.rx.recv() => {
                    self.handle_outbound_alert(req, target_addr).await;
                }
                _ = maintenance_interval.tick() => {
                    self.perform_maintenance(target_addr).await;
                }
            }
        }
    }

    async fn handle_outbound_alert(&mut self, req: OutboundAlertRequest, target_addr: SocketAddr) {
        let mut flags = 0u8;
        if req.is_failover {
            flags |= FLAG_FAILOVER;
        }

        // Check if circuit breaker allows transmission
        let can_send = {
            let mut cb = self.cb.write().await;
            cb.can_send()
        };

        if !can_send {
            warn!(
                "🛑 Peering link '{}' is OPEN. Spooling alert [{}] to SQLite storage",
                self.node.name, req.alert.alert_id
            );
            self.spool_alert(&req.alert).await;
            return;
        }

        match self.node.link_type {
            PeeringLinkType::Lora => {
                self.send_lora_burst(&req.alert, flags, target_addr).await;
            }
            PeeringLinkType::LoraSerial => {
                flags |= FLAG_ACK_REQ;
                self.send_lora_serial(&req.alert, flags).await;
            }
            PeeringLinkType::Lan | PeeringLinkType::Vpn => {
                flags |= FLAG_ACK_REQ;
                self.send_ip_arq(&req.alert, flags, target_addr).await;
            }
        }
    }

    async fn send_lora_serial(&mut self, alert: &Alert, flags: u8) {
        let fp = alert.fingerprint_u64();
        let packet = PeeringPacket::Alert(AlertPacket::from_alert(alert, flags));
        let serialized = match packet.serialize() {
            Ok(s) => s,
            Err(e) => {
                error!("Failed to serialize LoRa serial alert packet: {}", e);
                return;
            }
        };

        let is_critical = alert.severity == crate::models::AlertSeverity::Critical;
        let burst_count = self.node.burst_retries.unwrap_or(3).max(1);
        let base_wait_ms = self.node.burst_interval_ms.unwrap_or(1400).max(900);
        let max_jitter_ms = self.node.burst_jitter_ms.unwrap_or(350);

        let dev_path = self
            .node
            .serial_device
            .as_deref()
            .unwrap_or("/dev/ttyUSB0")
            .to_string();
        let has_real_tx = self.lora_transmitters.contains_key(&dev_path);

        let mut any_serial_dispatched = false;
        let mut ack_verified = false;

        for attempt in 0..burst_count {
            // Re-encrypt with a fresh 24-byte random nonce on every attempt so retries
            // produce distinct ciphertext bytes and SLIP escape sequences.
            let datagram = match encrypt_datagram(&self.key, &serialized) {
                Ok(d) => d,
                Err(e) => {
                    error!("Failed to encrypt LoRa serial datagram: {}", e);
                    return;
                }
            };

            let (ack_tx, ack_rx) = oneshot::channel();
            {
                let mut waiters = self.ack_waiters.lock().await;
                waiters.insert(fp, ack_tx);
            }

            if !self
                .send_lora_serial_raw_with_meta(&datagram, is_critical, Some(&alert.alert_id))
                .await
            {
                let mut waiters = self.ack_waiters.lock().await;
                waiters.remove(&fp);
                break;
            }

            any_serial_dispatched = true;

            if !has_real_tx {
                let mut waiters = self.ack_waiters.lock().await;
                waiters.remove(&fp);
                ack_verified = true;
                break;
            }

            let jitter_ms: u64 = if max_jitter_ms > 0 {
                rand::rng().random_range(0..=max_jitter_ms)
            } else {
                0
            };
            let wait_ms = base_wait_ms + (attempt as u64 * 400) + jitter_ms;

            match tokio::time::timeout(Duration::from_millis(wait_ms), ack_rx).await {
                Ok(Ok(())) => {
                    ack_verified = true;
                    info!(
                        "✅ [LoRa Serial ARQ Verified] Received over-the-air ACK from '{}' for alert [{}] (fp: 0x{:016x}) on attempt {}/{}",
                        self.node.name,
                        alert.alert_id,
                        fp,
                        attempt + 1,
                        burst_count
                    );
                    self.notify_bitchat_delivery(
                        &alert.alert_id,
                        "LoRa",
                        attempt + 1,
                        burst_count,
                    )
                    .await;
                    break;
                }
                _ => {
                    let mut waiters = self.ack_waiters.lock().await;
                    waiters.remove(&fp);
                    if attempt + 1 < burst_count {
                        info!(
                            "📻 [LoRa Serial ARQ Retry] No RF ACK within {}ms from '{}' for alert [{}]; transmitting redundant burst {}/{}",
                            wait_ms,
                            self.node.name,
                            alert.alert_id,
                            attempt + 2,
                            burst_count
                        );
                    }
                }
            }
        }

        if ack_verified {
            self.cb.write().await.record_success();
        } else {
            warn!(
                "🚨 [LoRa Serial ARQ Exhausted] No RF ACK after {} attempts to '{}'. Spooling alert [{}] to SQLite for background retry",
                burst_count, self.node.name, alert.alert_id
            );
            if !any_serial_dispatched {
                self.cb.write().await.record_failure();
            }
            self.spool_alert(alert).await;
        }
    }

    async fn send_lora_serial_raw_with_meta(
        &mut self,
        datagram: &[u8],
        is_critical: bool,
        alert_id: Option<&str>,
    ) -> bool {
        let framed = slip_encode(datagram);
        let mod_params = LoraModulation {
            spreading_factor: self.node.spreading_factor.unwrap_or(9),
            bandwidth_khz: self.node.bandwidth_khz.unwrap_or(125),
            ..Default::default()
        };
        let air_time_ms = mod_params.calculate_air_time_ms(datagram.len());

        {
            let mut limiter = self.lora_limiter.lock().await;
            if !limiter.can_transmit(air_time_ms, is_critical) {
                let wait = limiter.time_until_available();
                warn!(
                    "⏳ [LoRa Duty Cycle] ETSI 1% cap reached for peer '{}'. Throttling for {}ms",
                    self.node.name,
                    wait.as_millis()
                );
                sleep(wait).await;
            }
            limiter.record_transmission(air_time_ms);
        }

        let dev_path = self.node.serial_device.as_deref().unwrap_or("/dev/ttyUSB0");
        let baud_rate = self.node.baud_rate.unwrap_or(115200);

        debug!(
            "📻 [LoRa Serial] Transmitting SLIP-framed datagram ({} bytes, air-time: {:.1}ms) to {} at {} baud",
            framed.len(),
            air_time_ms,
            dev_path,
            baud_rate
        );

        if let Some(tx) = self.lora_transmitters.get(dev_path) {
            match tx.send(framed).await {
                Ok(()) => {
                    if let Some(id) = alert_id {
                        info!(
                            "✅ [LoRa Serial] Dispatched alert [{}] over {} ({:.1}ms air-time)",
                            id, dev_path, air_time_ms
                        );
                    }
                    true
                }
                Err(e) => {
                    warn!("⚠️ LoRa serial channel write failed for {}: {}", dev_path, e);
                    false
                }
            }
        } else {
            debug!(
                "Physical LoRa serial device '{}' transmitter channel not registered. Simulating virtual RF dispatch.",
                dev_path
            );
            true
        }
    }

    async fn send_lora_burst(&mut self, alert: &Alert, flags: u8, target_addr: SocketAddr) {
        let burst_count = self.node.burst_retries.unwrap_or(3);
        let base_interval = self.node.burst_interval_ms.unwrap_or(500);
        let max_jitter = self.node.burst_jitter_ms.unwrap_or(150);

        let packet = PeeringPacket::Alert(AlertPacket::from_alert(alert, flags));
        let serialized = match packet.serialize() {
            Ok(s) => s,
            Err(e) => {
                error!("Failed to serialize LoRa alert packet: {}", e);
                return;
            }
        };

        let datagram = match encrypt_datagram(&self.key, &serialized) {
            Ok(d) => d,
            Err(e) => {
                error!("Failed to encrypt LoRa datagram: {}", e);
                return;
            }
        };

        debug!(
            "📻 [LoRa Burst] Emitting {} burst transmissions to {} (datagram: {}B)",
            burst_count,
            target_addr,
            datagram.len()
        );

        let mut burst_succeeded = false;
        for attempt in 0..burst_count {
            match self.socket.send_to(&datagram, target_addr).await {
                Ok(_) => {
                    burst_succeeded = true;
                }
                Err(e) => {
                    warn!(
                        "⚠️ LoRa send_to failure on attempt {}/{}: {}",
                        attempt + 1,
                        burst_count,
                        e
                    );
                    self.cb.write().await.record_failure();
                    self.spool_alert(alert).await;
                    return;
                }
            }

            if attempt + 1 < burst_count {
                let jitter: u64 = if max_jitter > 0 {
                    rand::rng().random_range(0..=max_jitter)
                } else {
                    0
                };
                sleep(Duration::from_millis(base_interval + jitter)).await;
            }
        }

        if burst_succeeded {
            self.cb.write().await.record_success();
        }
    }

    async fn send_ip_arq(&mut self, alert: &Alert, flags: u8, target_addr: SocketAddr) {
        let fp = alert.fingerprint_u64();
        let packet = PeeringPacket::Alert(AlertPacket::from_alert(alert, flags));
        let serialized = match packet.serialize() {
            Ok(s) => s,
            Err(e) => {
                error!("Failed to serialize ARQ alert packet: {}", e);
                return;
            }
        };

        let datagram = match encrypt_datagram(&self.key, &serialized) {
            Ok(d) => d,
            Err(e) => {
                error!("Failed to encrypt ARQ datagram: {}", e);
                return;
            }
        };

        let max_attempts = self.max_ip_retries;
        let mut delivered = false;

        for attempt in 0..=max_attempts {
            // Register oneshot channel for incoming ACK
            let (ack_tx, ack_rx) = oneshot::channel();
            {
                let mut waiters = self.ack_waiters.lock().await;
                waiters.insert(fp, ack_tx);
            }

            if let Err(e) = self.socket.send_to(&datagram, target_addr).await {
                warn!(
                    "⚠️ UDP send error to '{}' (attempt {}): {}",
                    self.node.name,
                    attempt + 1,
                    e
                );
                let mut waiters = self.ack_waiters.lock().await;
                waiters.remove(&fp);
                self.cb.write().await.record_failure();
                break;
            }

            // Exponential backoff with full jitter
            let backoff_limit = std::cmp::min(
                self.max_timeout_ms,
                self.base_timeout_ms * (1 << attempt.min(5)),
            );
            let timeout_ms = rand::rng().random_range((self.base_timeout_ms / 2)..=backoff_limit);

            match tokio::time::timeout(Duration::from_millis(timeout_ms), ack_rx).await {
                Ok(Ok(())) => {
                    debug!(
                        "✅ [ARQ Verified] Received ACK from '{}' for fingerprint 0x{:016x} on attempt {}",
                        self.node.name,
                        fp,
                        attempt + 1
                    );
                    delivered = true;
                    self.cb.write().await.record_success();
                    self.notify_bitchat_delivery(
                        &alert.alert_id,
                        "Gateway",
                        attempt + 1,
                        max_attempts + 1,
                    )
                    .await;
                    break;
                }
                _ => {
                    warn!(
                        "⏱️ [ARQ Timeout] No ACK from '{}' for alert [{}] (attempt {}/{})",
                        self.node.name,
                        alert.alert_id,
                        attempt + 1,
                        max_attempts + 1
                    );
                    let mut waiters = self.ack_waiters.lock().await;
                    waiters.remove(&fp);
                }
            }
        }

        if !delivered {
            warn!(
                "🚨 ARQ exhausted all {} retries to '{}'. Spooling alert [{}]",
                max_attempts + 1,
                self.node.name,
                alert.alert_id
            );
            self.cb.write().await.record_failure();
            self.spool_alert(alert).await;
        }
    }

    async fn spool_alert(&self, alert: &Alert) {
        if let Some(ref storage) = self.storage {
            let fp = alert.fingerprint_u64();
            let packet =
                PeeringPacket::Alert(AlertPacket::from_alert(alert, FLAG_SPOOLED | FLAG_ACK_REQ));
            if let Ok(serialized) = packet.serialize()
                && let Ok(id) = storage
                    .spool_peering_packet_with_alert_id(
                        &self.node.name,
                        fp,
                        &serialized,
                        Some(&alert.alert_id),
                    )
                    .await
            {
                info!(
                    "💾 Spooled alert [{}] to SQLite peering_spool (id: {}, peer: '{}')",
                    alert.alert_id, id, self.node.name
                );
            }
        }
    }

    async fn perform_maintenance(&mut self, target_addr: SocketAddr) {
        let (state, canary_timeout) = {
            let cb = self.cb.read().await;
            (cb.state(), cb.canary_timeout())
        };

        // 1. If Circuit Breaker is HalfOpen, test channel recovery
        if state == CircuitState::HalfOpen {
            self.probe_half_open(target_addr, canary_timeout).await;
        }

        // 2. If Circuit Breaker is Closed, drain spooled records
        if state == CircuitState::Closed {
            self.drain_spool(target_addr).await;
        }
    }

    async fn probe_half_open(&mut self, target_addr: SocketAddr, canary_timeout: Duration) {
        match self.node.link_type {
            PeeringLinkType::Lora | PeeringLinkType::LoraSerial => {
                // Radio Optimistic probe: verify socket accepts a minimal datagram
                let canary = PeeringPacket::Alert(AlertPacket {
                    fp: 0,
                    ts: 0,
                    lvl: 0,
                    flags: FLAG_CANARY,
                    hop: 1,
                    src: "canary".to_string(),
                    code: "PING".to_string(),
                    desc: None,
                });
                if let Ok(ser) = canary.serialize()
                    && let Ok(datagram) = encrypt_datagram(&self.key, &ser)
                {
                    match self.socket.send_to(&datagram, target_addr).await {
                        Ok(_) => {
                            info!(
                                "✅ [Radio Optimistic Check] Local interface accepted canary packet for '{}'. Restoring CLOSED",
                                self.node.name
                            );
                            self.cb.write().await.record_success();
                        }
                        Err(e) => {
                            warn!(
                                "⚠️ [Radio Optimistic Check] Socket error for '{}': {}",
                                self.node.name, e
                            );
                            self.cb.write().await.record_failure();
                        }
                    }
                }
            }
            PeeringLinkType::Lan | PeeringLinkType::Vpn => {
                // Canary ARQ probe
                let canary_fp = rand::rng().random::<u64>();
                let canary = PeeringPacket::Alert(AlertPacket {
                    fp: canary_fp,
                    ts: 0,
                    lvl: 0,
                    flags: FLAG_CANARY | FLAG_ACK_REQ,
                    hop: 1,
                    src: "canary".to_string(),
                    code: "PING".to_string(),
                    desc: None,
                });

                if let Ok(ser) = canary.serialize()
                    && let Ok(datagram) = encrypt_datagram(&self.key, &ser)
                {
                    self.cb.write().await.mark_canary_dispatched();
                    let (ack_tx, ack_rx) = oneshot::channel();
                    {
                        let mut waiters = self.ack_waiters.lock().await;
                        waiters.insert(canary_fp, ack_tx);
                    }

                    if self.socket.send_to(&datagram, target_addr).await.is_ok() {
                        match tokio::time::timeout(canary_timeout, ack_rx).await {
                            Ok(Ok(())) => {
                                info!(
                                    "✅ [Canary ARQ Success] Peer '{}' acknowledged probe! Circuit RESTORED to CLOSED",
                                    self.node.name
                                );
                                self.cb.write().await.record_success();
                            }
                            _ => {
                                warn!(
                                    "🛑 [Canary ARQ Timeout] Peer '{}' failed to ACK canary probe",
                                    self.node.name
                                );
                                let mut waiters = self.ack_waiters.lock().await;
                                waiters.remove(&canary_fp);
                                self.cb.write().await.record_failure();
                            }
                        }
                    } else {
                        let mut waiters = self.ack_waiters.lock().await;
                        waiters.remove(&canary_fp);
                        self.cb.write().await.record_failure();
                    }
                }
            }
        }
    }

    async fn drain_spool(&mut self, target_addr: SocketAddr) {
        let Some(storage) = self.storage.clone() else {
            return;
        };

        if let Ok(spooled) = storage
            .get_spooled_peering_packets_with_meta(&self.node.name, 5)
            .await
        {
            if spooled.is_empty() {
                return;
            }

            info!(
                "📦 Draining {} spooled peering packet(s) for recovering peer '{}'...",
                spooled.len(),
                self.node.name
            );

            let dev_path = self
                .node
                .serial_device
                .as_deref()
                .unwrap_or("/dev/ttyUSB0")
                .to_string();
            let has_real_lora_tx = self.lora_transmitters.contains_key(&dev_path);

            for pkt in spooled {
                let id = pkt.id;
                let fp = pkt.fingerprint;
                let retry_num = pkt.retry_count.saturating_add(1);
                if let Ok(datagram) = encrypt_datagram(&self.key, &pkt.payload) {
                    let send_ok = if self.node.link_type == PeeringLinkType::LoraSerial {
                        if has_real_lora_tx {
                            let (ack_tx, ack_rx) = oneshot::channel();
                            {
                                let mut waiters = self.ack_waiters.lock().await;
                                waiters.insert(fp, ack_tx);
                            }
                            let spool_label = format!("spooled-{}", id);
                            if self
                                .send_lora_serial_raw_with_meta(&datagram, true, Some(&spool_label))
                                .await
                            {
                                match tokio::time::timeout(Duration::from_millis(2000), ack_rx).await
                                {
                                    Ok(Ok(())) => {
                                        info!(
                                            "✅ [LoRa Serial Spool Drained] Verified over-the-air ACK from '{}' for spooled packet id {} (fp: 0x{:016x})",
                                            self.node.name, id, fp
                                        );
                                        self.cb.write().await.record_success();
                                        if let Some(ref alert_id) = pkt.alert_id {
                                            self.notify_bitchat_delivery(
                                                alert_id,
                                                "LoRa",
                                                retry_num,
                                                0,
                                            )
                                            .await;
                                        }
                                        true
                                    }
                                    _ => {
                                        let mut waiters = self.ack_waiters.lock().await;
                                        waiters.remove(&fp);
                                        false
                                    }
                                }
                            } else {
                                let mut waiters = self.ack_waiters.lock().await;
                                waiters.remove(&fp);
                                false
                            }
                        } else {
                            self.send_lora_serial_raw_with_meta(&datagram, false, None)
                                .await
                        }
                    } else if matches!(
                        self.node.link_type,
                        PeeringLinkType::Lan | PeeringLinkType::Vpn
                    ) {
                        let (ack_tx, ack_rx) = oneshot::channel();
                        {
                            let mut waiters = self.ack_waiters.lock().await;
                            waiters.insert(fp, ack_tx);
                        }
                        if self.socket.send_to(&datagram, target_addr).await.is_ok() {
                            match tokio::time::timeout(Duration::from_millis(1500), ack_rx).await {
                                Ok(Ok(())) => {
                                    info!(
                                        "✅ [IP ARQ Spool Drained] Verified ACK from '{}' for spooled packet id {} (fp: 0x{:016x})",
                                        self.node.name, id, fp
                                    );
                                    self.cb.write().await.record_success();
                                    if let Some(ref alert_id) = pkt.alert_id {
                                        self.notify_bitchat_delivery(
                                            alert_id,
                                            "Gateway",
                                            retry_num,
                                            0,
                                        )
                                        .await;
                                    }
                                    true
                                }
                                _ => {
                                    let mut waiters = self.ack_waiters.lock().await;
                                    waiters.remove(&fp);
                                    false
                                }
                            }
                        } else {
                            let mut waiters = self.ack_waiters.lock().await;
                            waiters.remove(&fp);
                            false
                        }
                    } else {
                        self.socket.send_to(&datagram, target_addr).await.is_ok()
                    };

                    if send_ok {
                        let _ = storage.mark_peering_spool_delivered(id).await;
                        debug!(
                            "✅ Spool packet id {} delivered to '{}'",
                            id, self.node.name
                        );
                    } else {
                        let _ = storage.increment_peering_spool_retry(id).await;
                        break;
                    }
                }
                sleep(Duration::from_millis(100)).await;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::StorageConfig;
    use crate::models::{AlertSeverity, AlertSource};

    #[tokio::test]
    async fn test_lora_serial_spool_drain_verifies_ack_and_marks_delivered() {
        let storage = Arc::new(
            Storage::new(StorageConfig {
                enabled: true,
                path: ":memory:".to_string(),
                ..Default::default()
            })
            .expect("init memory storage"),
        );

        let dev_path = "/dev/ttyACM0".to_string();
        let (lora_tx, mut lora_rx) = mpsc::channel::<Vec<u8>>(8);
        let mut lora_map = HashMap::new();
        lora_map.insert(dev_path.clone(), lora_tx);

        let ack_waiters: AckWaiters = Arc::new(Mutex::new(HashMap::new()));
        let socket = Arc::new(UdpSocket::bind("127.0.0.1:0").await.unwrap());
        let target_addr: SocketAddr = "127.0.0.1:19876".parse().unwrap();

        let node = PeeringNodeConfig {
            name: "openalertd-gateway-arm".to_string(),
            addr: target_addr.to_string(),
            link_type: PeeringLinkType::LoraSerial,
            serial_device: Some(dev_path),
            baud_rate: Some(115200),
            spreading_factor: Some(7),
            bandwidth_khz: Some(125),
            duty_cycle_percent: Some(1.0),
            burst_retries: Some(3),
            burst_interval_ms: Some(1400),
            burst_jitter_ms: Some(350),
            max_ip_retries: None,
            base_timeout_ms: None,
            failure_threshold: Some(3),
            base_cooldown_secs: Some(60),
            shared_key: None,
            time_source: Some(true),
        };

        let cb = Arc::new(RwLock::new(PeeringCircuitBreaker::new(
            node.name.clone(),
            PeeringLinkType::LoraSerial,
            3,
            60,
            1800,
            3500,
        )));
        cb.write().await.record_failure();
        assert_eq!(cb.read().await.consecutive_failures(), 1);

        let (_req_tx, req_rx) = mpsc::channel::<OutboundAlertRequest>(4);
        let mut worker = PeerWorker {
            node,
            key: [0x11u8; 32],
            socket,
            ack_waiters: ack_waiters.clone(),
            storage: Some(storage.clone()),
            rx: req_rx,
            max_ip_retries: 3,
            base_timeout_ms: 250,
            max_timeout_ms: 8000,
            cb: cb.clone(),
            lora_limiter: Arc::new(Mutex::new(LoraDutyCycleLimiter::new(0.01))),
            lora_transmitters: Arc::new(lora_map),
            engine: Arc::new(RwLock::new(None)),
        };

        let alert = Alert {
            alert_id: "bitchat-dm-2a7bc99a-282EDCC062F84810".to_string(),
            severity: AlertSeverity::Critical,
            summary: "[SOS] (Jorge): alerta".to_string(),
            description: Some("[SOS] (Jorge): alerta".to_string()),
            source: AlertSource::BitChat,
            sender: Some("Jorge".to_string()),
            node: Some("openalertd-fog-arm".to_string()),
            starts_at: chrono::Utc::now(),
            destinations: vec!["peering".to_string()],
            origin_peer: None,
            hop: 3,
        };
        let fp = alert.fingerprint_u64();

        // Spool the alert as happens after 3 missed initial LoRa attempts
        worker.spool_alert(&alert).await;
        let spooled = storage
            .get_spooled_peering_packets_with_meta("openalertd-gateway-arm", 5)
            .await
            .unwrap();
        assert_eq!(spooled.len(), 1);
        assert_eq!(spooled[0].alert_id.as_deref(), Some(alert.alert_id.as_str()));

        // Simulate gateway returning an over-the-air LoRa RF ACK upon receiving the spooled frame
        let waiters_clone = ack_waiters.clone();
        let responder = tokio::spawn(async move {
            let framed = lora_rx.recv().await.expect("must receive SLIP-framed packet");
            assert!(!framed.is_empty());
            let mut waiters = waiters_clone.lock().await;
            let tx = waiters.remove(&fp).expect("waiter must be registered for fp");
            tx.send(()).unwrap();
        });

        worker.drain_spool(target_addr).await;
        responder.await.unwrap();

        // Spool must be marked delivered and circuit breaker failures cleared
        assert_eq!(
            storage
                .get_peer_spool_count("openalertd-gateway-arm")
                .await
                .unwrap(),
            0
        );
        assert_eq!(cb.read().await.consecutive_failures(), 0);
    }
}

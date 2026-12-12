//! # Embedded Alert Storage & Sliding-Window Persistence
//!
//! Provides a lean, zero-external-dependency embedded database layer using SQLite (bundled `rusqlite`).
//! Supports automatic fallback to RAM (`:memory:`) on read-only filesystems, sliding-window retention pruning,
//! cross-restart deduplication, and pending alert recovery after daemon restarts.

use crate::config::StorageConfig;
use crate::error::{OpenAlertError, Result};
use crate::models::{Alert, AlertSeverity, AlertSource, SmsRecord, SpoolStats};
use chrono::{DateTime, Utc};
use rusqlite::{Connection, params};
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use tokio::sync::Mutex;
use tracing::{info, warn};

/// Persistent peering spool record with original alert metadata for post-recovery notifications.
#[derive(Debug, Clone)]
pub struct SpooledPeeringPacket {
    pub id: i64,
    pub fingerprint: u64,
    pub payload: Vec<u8>,
    pub alert_id: Option<String>,
    pub retry_count: u32,
}

/// Embedded storage manager coordinating SQLite connections, schema, and pruning.
pub struct Storage {
    config: StorageConfig,
    conn: Arc<Mutex<Connection>>,
    in_memory: AtomicBool,
}

impl Storage {
    /// Initializes SQLite storage from configuration with automatic read-only/RAM fallback.
    pub fn new(config: StorageConfig) -> Result<Self> {
        let is_explicit_memory = config.path == ":memory:";
        let mut in_memory = is_explicit_memory;

        let conn_res = if is_explicit_memory {
            info!("💾 Initializing in-memory SQLite database (:memory:)");
            Connection::open_in_memory()
        } else {
            // Attempt to prepare directory for disk database
            let db_path = Path::new(&config.path);
            if let Some(parent) = db_path.parent()
                && !parent.as_os_str().is_empty()
                && let Err(e) = std::fs::create_dir_all(parent)
            {
                warn!(
                    "⚠️ Cannot create directory for DB path '{}': {}. Falling back to in-memory SQLite (:memory:)",
                    config.path, e
                );
                in_memory = true;
            }

            if in_memory {
                Connection::open_in_memory()
            } else {
                match Connection::open(&config.path) {
                    Ok(conn) => {
                        info!("💾 Opened persistent SQLite database at: {}", config.path);
                        Ok(conn)
                    }
                    Err(e) => {
                        warn!(
                            "⚠️ Failed to open persistent DB at '{}': {}. Filesystem may be read-only. Falling back to (:memory:)",
                            config.path, e
                        );
                        in_memory = true;
                        Connection::open_in_memory()
                    }
                }
            }
        };

        let conn = conn_res.map_err(OpenAlertError::Storage)?;

        // Configure performance and disk footprint pragmas
        if !in_memory {
            let _ = conn.execute_batch(
                "PRAGMA journal_mode = WAL;
                 PRAGMA synchronous = NORMAL;
                 PRAGMA auto_vacuum = INCREMENTAL;",
            );
        }

        // Initialize schema
        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS alerts (
                alert_id TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                summary TEXT NOT NULL,
                description TEXT,
                severity TEXT NOT NULL,
                source TEXT NOT NULL,
                sender TEXT,
                node TEXT,
                destinations TEXT NOT NULL,
                status TEXT NOT NULL, -- 'pending', 'dispatched'
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_alerts_fingerprint ON alerts(fingerprint);
            CREATE INDEX IF NOT EXISTS idx_alerts_created_at ON alerts(created_at);
            CREATE INDEX IF NOT EXISTS idx_alerts_status ON alerts(status);

            CREATE TABLE IF NOT EXISTS dedup_records (
                key TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_dedup_created_at ON dedup_records(created_at);

            CREATE TABLE IF NOT EXISTS peering_spool (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                peer_name TEXT NOT NULL,
                fingerprint INTEGER NOT NULL,
                payload BLOB NOT NULL,
                created_at INTEGER NOT NULL,
                retry_count INTEGER DEFAULT 0,
                status TEXT CHECK(status IN ('spooled', 'draining', 'delivered')) NOT NULL DEFAULT 'spooled',
                alert_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_peering_spool_peer ON peering_spool(peer_name, status);
            CREATE INDEX IF NOT EXISTS idx_peering_spool_fp ON peering_spool(fingerprint);

            CREATE TABLE IF NOT EXISTS sms_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                direction TEXT NOT NULL,
                phone_number TEXT NOT NULL,
                message TEXT NOT NULL,
                status TEXT NOT NULL,
                error_detail TEXT,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sms_records_created_at ON sms_records(created_at);

                        CREATE TABLE IF NOT EXISTS nostr_events (
                id TEXT PRIMARY KEY,
                pubkey TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                kind INTEGER NOT NULL,
                tags TEXT NOT NULL,
                content TEXT NOT NULL,
                sig TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_nostr_events_kind ON nostr_events(kind);
            CREATE INDEX IF NOT EXISTS idx_nostr_events_pubkey ON nostr_events(pubkey);
            CREATE INDEX IF NOT EXISTS idx_nostr_events_created_at ON nostr_events(created_at);

            CREATE TABLE IF NOT EXISTS sms_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );",
        )
        .map_err(OpenAlertError::Storage)?;

        // Backward-compatible schema migration: ensure `alert_id` exists on older `peering_spool` DBs
        let has_alert_id_col = conn
            .prepare("PRAGMA table_info(peering_spool)")
            .and_then(|mut stmt| {
                let names = stmt
                    .query_map([], |row| row.get::<_, String>(1))?
                    .filter_map(|r| r.ok())
                    .collect::<Vec<_>>();
                Ok(names.iter().any(|c| c == "alert_id"))
            })
            .unwrap_or(false);
        if !has_alert_id_col {
            conn.execute("ALTER TABLE peering_spool ADD COLUMN alert_id TEXT", [])
                .map_err(OpenAlertError::Storage)?;
        }

        Ok(Self {
            config,
            conn: Arc::new(Mutex::new(conn)),
            in_memory: AtomicBool::new(in_memory),
        })
    }

    /// Whether the database is currently running purely in RAM (ephemeral).
    pub fn is_in_memory(&self) -> bool {
        self.in_memory.load(Ordering::Relaxed)
    }

    /// Returns a reference to the active storage configuration.
    pub fn config(&self) -> &StorageConfig {
        &self.config
    }

    /// Saves a canonical Nostr event into persistent storage.
    pub async fn save_nostr_event(&self, event: &crate::models::NostrEvent) -> Result<bool> {
        let conn = self.conn.lock().await;
        let tags_json = serde_json::to_string(&event.tags).unwrap_or_else(|_| "[]".to_string());
        let res = conn.execute(
            "INSERT OR IGNORE INTO nostr_events (id, pubkey, created_at, kind, tags, content, sig) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            rusqlite::params![event.id, event.pubkey, event.created_at, event.kind, tags_json, event.content, event.sig],
        ).map_err(OpenAlertError::Storage)?;
        Ok(res > 0)
    }

    /// Queries Nostr events matching a set of filter parameters.
    #[allow(clippy::too_many_arguments)]
    pub async fn query_nostr_events(
        &self,
        kinds: Option<&[u64]>,
        authors: Option<&[String]>,
        since: Option<u64>,
        until: Option<u64>,
        tag_p: Option<&[String]>,
        tag_e: Option<&[String]>,
        limit: usize,
    ) -> Result<Vec<crate::models::NostrEvent>> {
        let conn = self.conn.lock().await;
        let mut query = "SELECT id, pubkey, created_at, kind, tags, content, sig FROM nostr_events WHERE 1=1".to_string();

        if let Some(s) = since {
            query.push_str(&format!(" AND created_at >= {}", s));
        }
        if let Some(u) = until {
            query.push_str(&format!(" AND created_at <= {}", u));
        }
        if let Some(k_list) = kinds && !k_list.is_empty() {
            let kinds_str = k_list.iter().map(|k| k.to_string()).collect::<Vec<_>>().join(",");
            query.push_str(&format!(" AND kind IN ({})", kinds_str));
        }
        if let Some(a_list) = authors && !a_list.is_empty() {
            let authors_str = a_list.iter().map(|a| format!("\x27{}\x27", a.replace("\x27", ""))).collect::<Vec<_>>().join(",");
            query.push_str(&format!(" AND pubkey IN ({})", authors_str));
        }

        query.push_str(" ORDER BY created_at DESC LIMIT ");
        let query_limit = limit.clamp(1, 500);
        query.push_str(&format!("{}", query_limit));

        let mut stmt = conn.prepare(&query).map_err(OpenAlertError::Storage)?;
        let rows = stmt.query_map([], |row| {
            let id: String = row.get(0)?;
            let pubkey: String = row.get(1)?;
            let created_at: u64 = row.get(2)?;
            let kind: u64 = row.get(3)?;
            let tags_raw: String = row.get(4)?;
            let content: String = row.get(5)?;
            let sig: String = row.get(6)?;

            let tags: Vec<Vec<String>> = serde_json::from_str(&tags_raw).unwrap_or_default();
            Ok(crate::models::NostrEvent {
                id,
                pubkey,
                created_at,
                kind,
                tags,
                content,
                sig,
            })
        }).map_err(OpenAlertError::Storage)?;

        let mut matched = Vec::new();
        for ev in rows.flatten() {
                // Filter by #p tag if specified
                if let Some(p_filters) = tag_p && !p_filters.is_empty() {
                    let has_matching_p = ev.tags.iter().any(|t| {
                        t.len() >= 2 && t[0] == "p" && p_filters.iter().any(|pf| pf.eq_ignore_ascii_case(&t[1]))
                    });
                    if !has_matching_p {
                        continue;
                    }
                }
                // Filter by #e tag if specified
                if let Some(e_filters) = tag_e && !e_filters.is_empty() {
                    let has_matching_e = ev.tags.iter().any(|t| {
                        t.len() >= 2 && t[0] == "e" && e_filters.iter().any(|ef| ef.eq_ignore_ascii_case(&t[1]))
                    });
                    if !has_matching_e {
                        continue;
                    }
                }
                matched.push(ev);
        }
        Ok(matched)
    }


    /// Checks if any of the provided candidate deduplication keys have been seen within the TTL window.
    pub async fn is_duplicate(
        &self,
        keys: &[String],
        dedup_ttl_seconds: u64,
    ) -> Result<(bool, Option<String>)> {
        let conn = self.conn.lock().await;
        let now = Utc::now().timestamp();
        let cutoff = now.saturating_sub(dedup_ttl_seconds as i64);

        for key in keys {
            let mut stmt = conn
                .prepare_cached(
                    "SELECT key FROM dedup_records WHERE key = ?1 AND created_at >= ?2 LIMIT 1",
                )
                .map_err(OpenAlertError::Storage)?;

            let exists = stmt
                .query_row(params![key, cutoff], |row| row.get::<_, String>(0))
                .ok();

            if let Some(matched) = exists {
                return Ok((true, Some(matched)));
            }
        }

        Ok((false, None))
    }

    /// Records candidate deduplication keys into the persistent storage.
    pub async fn record_dedup_keys(&self, keys: &[String]) -> Result<()> {
        let conn = self.conn.lock().await;
        let now = Utc::now().timestamp();

        for key in keys {
            conn.execute(
                "INSERT OR REPLACE INTO dedup_records (key, created_at) VALUES (?1, ?2)",
                params![key, now],
            )
            .map_err(OpenAlertError::Storage)?;
        }

        Ok(())
    }

    /// Inserts or updates an alert record with initial status (e.g. 'pending').
    pub async fn record_alert(&self, alert: &Alert, status: &str) -> Result<()> {
        let conn = self.conn.lock().await;
        let destinations_json =
            serde_json::to_string(&alert.destinations).unwrap_or_else(|_| "[]".to_string());
        let severity_str = format!("{:?}", alert.severity).to_lowercase();
        let source_str = format!("{:?}", alert.source).to_lowercase();
        let created_at = alert.starts_at.timestamp();

        conn.execute(
            "INSERT OR REPLACE INTO alerts (
                alert_id, fingerprint, summary, description, severity,
                source, sender, node, destinations, status, created_at
            ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)",
            params![
                alert.alert_id,
                alert.fingerprint(),
                alert.summary,
                alert.description,
                severity_str,
                source_str,
                alert.sender,
                alert.node,
                destinations_json,
                status,
                created_at,
            ],
        )
        .map_err(OpenAlertError::Storage)?;

        Ok(())
    }

    /// Marks an alert as successfully dispatched across all egress drivers.
    pub async fn mark_dispatched(&self, alert_id: &str) -> Result<()> {
        let conn = self.conn.lock().await;
        conn.execute(
            "UPDATE alerts SET status = 'dispatched' WHERE alert_id = ?1",
            params![alert_id],
        )
        .map_err(OpenAlertError::Storage)?;

        Ok(())
    }

    /// Retrieves all unacknowledged / pending alerts within the retention sliding window.
    pub async fn get_pending_alerts(&self, retention_seconds: u64) -> Result<Vec<Alert>> {
        let conn = self.conn.lock().await;
        let now = Utc::now().timestamp();
        let cutoff = now.saturating_sub(retention_seconds as i64);

        let mut stmt = conn
            .prepare_cached(
                "SELECT alert_id, summary, description, severity, source, sender, node, destinations, created_at
                 FROM alerts
                 WHERE status = 'pending' AND created_at >= ?1
                 ORDER BY created_at ASC",
            )
            .map_err(OpenAlertError::Storage)?;

        let rows = stmt
            .query_map(params![cutoff], |row| {
                let alert_id: String = row.get(0)?;
                let summary: String = row.get(1)?;
                let description: Option<String> = row.get(2)?;
                let severity_str: String = row.get(3)?;
                let _source_str: String = row.get(4)?;
                let sender: Option<String> = row.get(5)?;
                let node: Option<String> = row.get(6)?;
                let destinations_json: String = row.get(7)?;
                let created_at: i64 = row.get(8)?;

                let severity = AlertSeverity::parse_str(&severity_str);
                let destinations: Vec<String> =
                    serde_json::from_str(&destinations_json).unwrap_or_default();
                let starts_at = DateTime::from_timestamp(created_at, 0).unwrap_or_else(Utc::now);

                Ok(Alert {
                    alert_id,
                    severity,
                    summary,
                    description,
                    source: AlertSource::Rest, // recover as managed ingress
                    sender,
                    node,
                    starts_at,
                    destinations,
                    origin_peer: None,
                    hop: 3,
                })
            })
            .map_err(OpenAlertError::Storage)?;

        let mut alerts = Vec::new();
        for alert in rows.flatten() {
            alerts.push(alert);
        }

        Ok(alerts)
    }

    /// Prunes expired alerts and deduplication records older than the sliding window retention.
    pub async fn prune(&self, retention_seconds: u64) -> Result<usize> {
        let conn = self.conn.lock().await;
        let now = Utc::now().timestamp();
        let cutoff = now.saturating_sub(retention_seconds as i64);

        let deleted_alerts = conn
            .execute("DELETE FROM alerts WHERE created_at < ?1", params![cutoff])
            .map_err(OpenAlertError::Storage)?;

        let deleted_dedup = conn
            .execute(
                "DELETE FROM dedup_records WHERE created_at < ?1",
                params![cutoff],
            )
            .map_err(OpenAlertError::Storage)?;

        let deleted_spool = conn
            .execute(
                "DELETE FROM peering_spool WHERE (status = 'delivered' AND created_at < ?1) OR created_at < ?2",
                params![cutoff, cutoff.saturating_sub(retention_seconds as i64 * 3)],
            )
            .unwrap_or(0);

        let total_pruned = deleted_alerts + deleted_dedup + deleted_spool;
        if total_pruned > 0 && !self.is_in_memory() {
            let _ = conn.execute("PRAGMA incremental_vacuum(50);", []);
        }

        Ok(total_pruned)
    }

    /// Spools an outbound peering packet for a specific peer when link is down or circuit is open.
    pub async fn spool_peering_packet(
        &self,
        peer_name: &str,
        fingerprint: u64,
        payload: &[u8],
    ) -> Result<i64> {
        self.spool_peering_packet_with_alert_id(peer_name, fingerprint, payload, None)
            .await
    }

    /// Spools an outbound peering packet along with its originating `alert_id` so post-recovery
    /// spool drainage can emit upstream delivery ACKs (e.g. back to a BitChat BLE peer).
    pub async fn spool_peering_packet_with_alert_id(
        &self,
        peer_name: &str,
        fingerprint: u64,
        payload: &[u8],
        alert_id: Option<&str>,
    ) -> Result<i64> {
        let conn = self.conn.lock().await;
        let now = Utc::now().timestamp();
        conn.execute(
            "INSERT INTO peering_spool (peer_name, fingerprint, payload, created_at, status, alert_id)
             VALUES (?1, ?2, ?3, ?4, 'spooled', ?5)",
            params![peer_name, fingerprint as i64, payload, now, alert_id],
        )
        .map_err(OpenAlertError::Storage)?;
        Ok(conn.last_insert_rowid())
    }

    /// Fetches spooled peering packets for a peer in chronological FIFO order.
    pub async fn get_spooled_peering_packets(
        &self,
        peer_name: &str,
        limit: usize,
    ) -> Result<Vec<(i64, u64, Vec<u8>)>> {
        let packets = self
            .get_spooled_peering_packets_with_meta(peer_name, limit)
            .await?;
        Ok(packets
            .into_iter()
            .map(|p| (p.id, p.fingerprint, p.payload))
            .collect())
    }

    /// Fetches spooled peering packets with full metadata (`alert_id`, `retry_count`) in FIFO order.
    pub async fn get_spooled_peering_packets_with_meta(
        &self,
        peer_name: &str,
        limit: usize,
    ) -> Result<Vec<SpooledPeeringPacket>> {
        let conn = self.conn.lock().await;
        let mut stmt = conn
            .prepare(
                "SELECT id, fingerprint, payload, alert_id, COALESCE(retry_count, 0) FROM peering_spool
                 WHERE peer_name = ?1 AND status = 'spooled'
                 ORDER BY id ASC LIMIT ?2",
            )
            .map_err(OpenAlertError::Storage)?;

        let rows = stmt
            .query_map(params![peer_name, limit as i64], |row| {
                let id: i64 = row.get(0)?;
                let fp_i64: i64 = row.get(1)?;
                let payload: Vec<u8> = row.get(2)?;
                let alert_id: Option<String> = row.get(3)?;
                let retry_count: i64 = row.get(4)?;
                Ok(SpooledPeeringPacket {
                    id,
                    fingerprint: fp_i64 as u64,
                    payload,
                    alert_id,
                    retry_count: retry_count.max(0) as u32,
                })
            })
            .map_err(OpenAlertError::Storage)?;

        let mut results = Vec::new();
        for r in rows.flatten() {
            results.push(r);
        }
        Ok(results)
    }

    /// Marks a spooled peering packet as delivered or permanently resolved.
    pub async fn mark_peering_spool_delivered(&self, id: i64) -> Result<()> {
        let conn = self.conn.lock().await;
        conn.execute(
            "UPDATE peering_spool SET status = 'delivered' WHERE id = ?1",
            params![id],
        )
        .map_err(OpenAlertError::Storage)?;
        Ok(())
    }

    /// Increments retry count on a spooled peering packet.
    pub async fn increment_peering_spool_retry(&self, id: i64) -> Result<()> {
        let conn = self.conn.lock().await;
        conn.execute(
            "UPDATE peering_spool SET retry_count = retry_count + 1 WHERE id = ?1",
            params![id],
        )
        .map_err(OpenAlertError::Storage)?;
        Ok(())
    }

    /// Aggregates spool backlog statistics across states.
    pub async fn get_spool_stats(&self) -> Result<SpoolStats> {
        let conn = self.conn.lock().await;
        let mut stmt = conn
            .prepare("SELECT status, count(*) FROM peering_spool GROUP BY status")
            .map_err(OpenAlertError::Storage)?;

        let mut spooled = 0;
        let mut delivered = 0;
        let mut total = 0;

        let rows = stmt
            .query_map([], |row| {
                let status: String = row.get(0)?;
                let count: i64 = row.get(1)?;
                Ok((status, count as usize))
            })
            .map_err(OpenAlertError::Storage)?;

        for r in rows.flatten() {
            total += r.1;
            match r.0.as_str() {
                "spooled" => spooled = r.1,
                "delivered" => delivered = r.1,
                _ => {}
            }
        }

        Ok(SpoolStats {
            spooled,
            delivered,
            total,
        })
    }

    /// Returns count of spooled packets waiting for a specific peer.
    pub async fn get_peer_spool_count(&self, peer_name: &str) -> Result<usize> {
        let conn = self.conn.lock().await;
        let mut stmt = conn
            .prepare(
                "SELECT count(*) FROM peering_spool WHERE peer_name = ?1 AND status = 'spooled'",
            )
            .map_err(OpenAlertError::Storage)?;
        let count: i64 = stmt
            .query_row(params![peer_name], |row| row.get(0))
            .unwrap_or(0);
        Ok(count as usize)
    }

    /// Purges all records from the peering spool table.
    pub async fn purge_peering_spool(&self) -> Result<usize> {
        let conn = self.conn.lock().await;
        let deleted = conn
            .execute("DELETE FROM peering_spool", [])
            .map_err(OpenAlertError::Storage)?;
        Ok(deleted)
    }

    /// Inserts an SMS transaction record (inbound or outbound) and returns its row ID.
    pub async fn record_sms(
        &self,
        direction: &str,
        phone_number: &str,
        message: &str,
        status: &str,
        error_detail: Option<&str>,
    ) -> Result<i64> {
        let conn = self.conn.lock().await;
        let created_at = Utc::now().timestamp();
        conn.execute(
            "INSERT INTO sms_records (direction, phone_number, message, status, error_detail, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![direction, phone_number, message, status, error_detail, created_at],
        )
        .map_err(OpenAlertError::Storage)?;
        Ok(conn.last_insert_rowid())
    }

    /// Fetches recent SMS records ordered newest first.
    pub async fn get_recent_sms(&self, limit: u32) -> Result<Vec<SmsRecord>> {
        let conn = self.conn.lock().await;
        let mut stmt = conn
            .prepare(
                "SELECT id, direction, phone_number, message, status, error_detail, created_at
                 FROM sms_records
                 ORDER BY id DESC LIMIT ?1",
            )
            .map_err(OpenAlertError::Storage)?;

        let rows = stmt
            .query_map(params![limit as i64], |row| {
                Ok(SmsRecord {
                    id: row.get(0)?,
                    direction: row.get(1)?,
                    phone_number: row.get(2)?,
                    message: row.get(3)?,
                    status: row.get(4)?,
                    error_detail: row.get(5)?,
                    created_at: row.get(6)?,
                })
            })
            .map_err(OpenAlertError::Storage)?;

        let mut list = Vec::new();
        for r in rows.flatten() {
            list.push(r);
        }
        Ok(list)
    }

    /// Prunes SMS records older than ttl_minutes. If ttl_minutes is 0, records are never pruned.
    pub async fn prune_sms(&self, ttl_minutes: u64) -> Result<usize> {
        if ttl_minutes == 0 {
            return Ok(0);
        }
        let conn = self.conn.lock().await;
        let cutoff = Utc::now().timestamp() - (ttl_minutes as i64 * 60);
        let deleted = conn
            .execute(
                "DELETE FROM sms_records WHERE created_at < ?1",
                params![cutoff],
            )
            .map_err(OpenAlertError::Storage)?;
        Ok(deleted)
    }

    /// Retrieves an SMS setting value by key from SQLite.
    pub async fn get_sms_setting(&self, key: &str) -> Result<Option<String>> {
        let conn = self.conn.lock().await;
        let mut stmt = conn
            .prepare("SELECT value FROM sms_settings WHERE key = ?1")
            .map_err(OpenAlertError::Storage)?;
        let res = stmt.query_row(params![key], |row| row.get(0)).ok();
        Ok(res)
    }

    /// Persists an SMS setting key-value pair in SQLite (upsert).
    pub async fn set_sms_setting(&self, key: &str, value: &str) -> Result<()> {
        let conn = self.conn.lock().await;
        conn.execute(
            "INSERT INTO sms_settings (key, value) VALUES (?1, ?2)
             ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            params![key, value],
        )
        .map_err(OpenAlertError::Storage)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn test_peering_spool_legacy_migration_and_alert_id_metadata() {
        let tmp_db = std::env::temp_dir().join(format!(
            "openalert_spool_migration_{}.db",
            std::process::id()
        ));
        let _ = std::fs::remove_file(&tmp_db);

        // Create legacy `peering_spool` table *without* the `alert_id` column
        {
            let conn = Connection::open(&tmp_db).unwrap();
            conn.execute_batch(
                "CREATE TABLE peering_spool (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    peer_name TEXT NOT NULL,
                    fingerprint INTEGER NOT NULL,
                    payload BLOB NOT NULL,
                    created_at INTEGER NOT NULL,
                    retry_count INTEGER DEFAULT 0,
                    status TEXT CHECK(status IN ('spooled', 'draining', 'delivered')) NOT NULL DEFAULT 'spooled'
                );
                INSERT INTO peering_spool (peer_name, fingerprint, payload, created_at, retry_count, status)
                VALUES ('openalertd-gateway-arm', 12345, X'CAFEBABE', 1700000000, 2, 'spooled');",
            )
            .unwrap();
        }

        // Opening Storage must migrate cleanly without losing legacy rows
        let storage = Storage::new(StorageConfig {
            enabled: true,
            path: tmp_db.to_string_lossy().to_string(),
            ..Default::default()
        })
        .expect("Legacy DB migration must succeed");

        let new_id = storage
            .spool_peering_packet_with_alert_id(
                "openalertd-gateway-arm",
                0xcb87fa12c94d99ee,
                b"lora-payload",
                Some("bitchat-dm-2a7bc99a-282EDCC062F84810"),
            )
            .await
            .unwrap();
        assert!(new_id > 1);

        let rows = storage
            .get_spooled_peering_packets_with_meta("openalertd-gateway-arm", 10)
            .await
            .unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0].alert_id, None);
        assert_eq!(rows[0].retry_count, 2);
        assert_eq!(
            rows[1].alert_id.as_deref(),
            Some("bitchat-dm-2a7bc99a-282EDCC062F84810")
        );
        assert_eq!(rows[1].fingerprint, 0xcb87fa12c94d99ee);
        assert_eq!(rows[1].retry_count, 0);

        let _ = std::fs::remove_file(&tmp_db);
        let _ = std::fs::remove_file(format!("{}-wal", tmp_db.display()));
        let _ = std::fs::remove_file(format!("{}-shm", tmp_db.display()));
    }
}

//! What a spool drain leaves behind when the archive drive goes away under it.

use super::*;

const BODIES: usize = 3;

struct Store {
    root: PathBuf,
    config: BodyLoggerConfig,
    logger: Option<BodyLogger>,
    /// The sealed segments in the order the drain takes them. Usually one; two when
    /// the recording ran across a rotation (every 15 minutes of the clock).
    sources: Vec<PathBuf>,
}

impl Store {
    /// [`BODIES`] bodies in sealed spool segments, recorded while the archive drive
    /// (`mount`) was away; the drive is there when this returns.
    fn new(tag: &str) -> Self {
        let root = std::env::temp_dir().join(format!(
            "sb-drain-{tag}-{}-{}",
            std::process::id(),
            NEXT_SEGMENT_ID.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        let config = BodyLoggerConfig {
            state_dir: root.join("state"),
            archive_root: root.join("mount/capture"),
            legacy_jsonl: None,
            inline_threshold_bytes: 1,
        };
        fs::write(root.join("mount"), b"offline").unwrap();
        let logger = BodyLogger::new(config.clone()).unwrap();
        let mut sources = Vec::new();
        for n in 0..BODIES {
            let record = logger
                .record(BodyEventInput {
                    request_id: request(n),
                    capture_stage: CaptureStage::ClientInbound,
                    protocol: "fixture".into(),
                    upstream: None,
                    model: None,
                    status: None,
                    content_type: None,
                    metadata: serde_json::json!({}),
                    body: body(n),
                })
                .unwrap();
            sources.push(PathBuf::from(record.archive_path));
        }
        logger.seal_active().unwrap();
        sources.sort();
        sources.dedup();
        fs::remove_file(root.join("mount")).unwrap();
        fs::create_dir_all(&config.archive_root).unwrap();
        Self {
            root,
            config,
            logger: Some(logger),
            sources,
        }
    }

    fn logger(&self) -> &BodyLogger {
        self.logger.as_ref().unwrap()
    }

    fn index(&self) -> Connection {
        Connection::open(&self.logger().index_path).unwrap()
    }

    /// The segment the drain takes first, so the one the drive goes away under.
    fn first_source(&self) -> &Path {
        &self.sources[0]
    }

    fn listed_segments(&self) -> Vec<PathBuf> {
        let index = self.index();
        let mut listed = index
            .prepare("SELECT segment_path FROM body_segments ORDER BY segment_path")
            .unwrap();
        let paths = listed
            .query_map([], |row| row.get::<_, String>(0))
            .unwrap()
            .map(|path| PathBuf::from(path.unwrap()))
            .collect();
        paths
    }

    fn drain(&self, conn: &mut Connection) -> Result<u64> {
        let mut report = GcReport {
            refused: None,
            dry_run: false,
            drain_only: true,
            keep_days: 3,
            cutoff_day: String::new(),
            archive_available: true,
            candidate_days: Vec::new(),
            events_deleted: 0,
            blobs_deleted: 0,
            spool_blobs_drained: 0,
            spool_segments_drained: 0,
            spool_day_files_drained: 0,
            spool_segments_held: Vec::new(),
        };
        self.logger()
            .drain_spool(conn, now_unix_ms(), &mut report, None)?;
        Ok(report.spool_segments_drained)
    }

    /// Drains while the drive goes away at the first index commit for which `when`
    /// holds. `when` sees the index as it was before that commit.
    fn drain_losing_the_drive(
        &self,
        when: impl Fn(&Connection, &Path) -> bool + Send + 'static,
    ) -> Result<u64> {
        let mut conn = open_index_connection_for_maintenance(&self.logger().index_path).unwrap();
        let before = self.index();
        let source = self.first_source().to_path_buf();
        let (mount, away) = (self.root.join("mount"), self.root.join("mount-away"));
        conn.commit_hook(Some(move || {
            if !away.exists() && when(&before, &source) {
                fs::rename(&mount, &away).unwrap();
            }
            false
        }))
        .unwrap();
        let drained = self.drain(&mut conn);
        assert!(!self.root.join("mount").exists(), "the drive never left");
        drained
    }

    fn drive_returns(&self) {
        fs::rename(self.root.join("mount-away"), self.root.join("mount")).unwrap();
    }

    fn assert_drain_finishes(&self) {
        let mut conn = open_index_connection_for_maintenance(&self.logger().index_path).unwrap();
        let drained = self.drain(&mut conn).unwrap();
        assert_eq!(drained, self.sources.len() as u64, "every segment drains");
        for source in &self.sources {
            assert!(!source.exists(), "{} is left", source.display());
        }
    }

    fn rebuild_index(&mut self) {
        self.logger.take();
        let index = self.config.state_dir.join("body").join(CURRENT_INDEX_FILE);
        for file in [index.clone(), wal_path(&index), shm_path(&index)] {
            let _ = fs::remove_file(file);
        }
        self.logger = Some(BodyLogger::new(self.config.clone()).unwrap());
    }

    fn assert_source_kept(&self) {
        for source in &self.sources {
            assert!(source.exists(), "the last reachable copy was removed");
            assert!(segment_manifest_path(source).exists());
        }
    }

    fn assert_every_body_reads(&self) {
        for n in 0..BODIES {
            let events = self.logger().events_for_request(&request(n)).unwrap();
            assert_eq!(events.len(), 1, "{}", request(n));
            assert_eq!(self.logger().read_record_body(&events[0]).unwrap(), body(n));
            assert_eq!(
                self.logger().read_blob(&events[0].body_sha256).unwrap(),
                body(n)
            );
        }
    }
}

impl Drop for Store {
    fn drop(&mut self) {
        self.logger.take();
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn request(n: usize) -> String {
    format!("drain-{n}")
}

fn body(n: usize) -> Vec<u8> {
    format!("body number {n} of the drained segment").into_bytes()
}

fn rows_at(conn: &Connection, table: &str, path: &Path) -> i64 {
    conn.query_row(
        &format!("SELECT COUNT(*) FROM {table} WHERE archive_path = ?1"),
        [path.to_string_lossy()],
        |row| row.get(0),
    )
    .unwrap()
}

fn first_piece(_: &Connection, _: &Path) -> bool {
    true
}

fn closing_transaction(before: &Connection, source: &Path) -> bool {
    rows_at(before, "body_events", source) == 0
}

#[test]
fn a_drive_gone_between_two_pieces_stops_the_drain_and_keeps_the_source() {
    let store = Store::new("gone-between");
    let error = store.drain_losing_the_drive(first_piece).unwrap_err();
    assert!(error.to_string().contains("source is kept"), "{error}");
    store.assert_source_kept();
    assert_eq!(
        rows_at(&store.index(), "body_blobs", store.first_source()),
        0,
        "first piece moved"
    );
    assert_eq!(store.listed_segments(), store.sources, "no segment moved");

    store.drive_returns();
    store.assert_every_body_reads();
    store.assert_drain_finishes();
    store.assert_every_body_reads();
}

#[test]
fn a_drive_gone_at_the_closing_transaction_keeps_the_source() {
    let store = Store::new("gone-closing");
    let error = store
        .drain_losing_the_drive(closing_transaction)
        .unwrap_err();
    assert!(error.to_string().contains("source is kept"), "{error}");
    store.assert_source_kept();

    store.drive_returns();
    store.assert_every_body_reads();
    store.assert_drain_finishes();
    store.assert_every_body_reads();
}

#[test]
fn a_drive_that_never_returns_leaves_a_source_the_index_can_be_rebuilt_from() {
    for (tag, when) in [
        (
            "never-between",
            first_piece as fn(&Connection, &Path) -> bool,
        ),
        ("never-closing", closing_transaction),
    ] {
        let mut store = Store::new(tag);
        store.drain_losing_the_drive(when).unwrap_err();
        store.rebuild_index();
        store.assert_every_body_reads();
    }
}

#[test]
fn an_index_rebuilt_while_both_copies_exist_reads_every_body() {
    for (tag, when) in [
        (
            "both-between",
            first_piece as fn(&Connection, &Path) -> bool,
        ),
        ("both-closing", closing_transaction),
    ] {
        let mut store = Store::new(tag);
        store.drain_losing_the_drive(when).unwrap_err();
        store.drive_returns();
        store.rebuild_index();
        store.assert_every_body_reads();
        store.assert_drain_finishes();
        store.assert_every_body_reads();
    }
}

#[test]
fn an_empty_new_drive_gets_a_new_copy_from_the_kept_source() {
    for (tag, when) in [
        ("new-between", first_piece as fn(&Connection, &Path) -> bool),
        ("new-closing", closing_transaction),
    ] {
        let store = Store::new(tag);
        store.drain_losing_the_drive(when).unwrap_err();
        fs::create_dir_all(&store.config.archive_root).unwrap();
        store.assert_drain_finishes();
        store.assert_every_body_reads();
    }
}

#[test]
fn a_recovery_between_the_stop_and_the_next_drain_does_not_block_it() {
    let store = Store::new("recovered");
    store
        .drain_losing_the_drive(closing_transaction)
        .unwrap_err();
    store.drive_returns();
    store.logger().recover_segments_now().unwrap();
    store.assert_drain_finishes();
    store.assert_every_body_reads();
    assert_eq!(
        store.listed_segments().len(),
        store.sources.len(),
        "every segment is listed once"
    );
}

#[test]
fn a_row_that_arrives_after_the_lists_are_read_moves_with_the_segment() {
    let store = Store::new("late-row");
    store
        .index()
        .execute_batch(
            "CREATE TRIGGER late_row AFTER UPDATE OF archive_path ON body_events
             WHEN OLD.storage = 'spool_segment'
              AND NOT EXISTS (SELECT 1 FROM body_events WHERE event_id = 'late')
             BEGIN
               INSERT INTO body_blobs VALUES
                 ('late', 1, 1, 'spool_segment', OLD.archive_path, 1, 0);
               INSERT INTO body_events VALUES
                 ('late', 'late', 0, 'client_inbound', 'fixture', NULL, NULL, NULL, NULL,
                  'late', 1, 1, OLD.archive_path, 'spool_segment', 1, 'raw_local', 0, '{}');
             END;",
        )
        .unwrap();
    store.assert_drain_finishes();
    let late: i64 = store
        .index()
        .query_row(
            "SELECT COUNT(*) FROM body_events WHERE event_id = 'late'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(late, 1, "the late row never arrived");
    for source in &store.sources {
        assert_eq!(rows_at(&store.index(), "body_events", source), 0);
        assert_eq!(rows_at(&store.index(), "body_blobs", source), 0);
    }
}

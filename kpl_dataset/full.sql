-- 在精简版公开结构上追加 v0.3.0 的八个核验字段。
ALTER TABLE games ADD COLUMN tencent_bp_source_status TEXT;
ALTER TABLE games ADD COLUMN tencent_bp_status TEXT;
ALTER TABLE games ADD COLUMN order_evidence_url TEXT;
ALTER TABLE lineups ADD COLUMN player_alias TEXT;
ALTER TABLE bp_actions ADD COLUMN source TEXT NOT NULL DEFAULT 'tencent_bp'
  CHECK(source IN ('tencent_bp','tencent_lineup','hupu_report','tencent_report'));
ALTER TABLE bp_actions ADD COLUMN evidence_url TEXT;
ALTER TABLE bp_actions ADD COLUMN review_status TEXT
  CHECK(review_status IN ('confirmed_empty','unresolved','report_recovered'));
ALTER TABLE bp_actions ADD COLUMN order_basis TEXT;

-- 交接车在整秒后的 800 毫秒到柜，样本时刻需要毫秒精度才能按交柜边界认领。
CREATE TABLE humidity_samples_v2 (
    sample TEXT PRIMARY KEY,
    loan TEXT NOT NULL,
    loan_revision INTEGER NOT NULL,
    observed_at INTEGER NOT NULL,
    basis_points INTEGER NOT NULL CHECK(basis_points BETWEEN 0 AND 10000),
    FOREIGN KEY(loan,loan_revision) REFERENCES loans_revisions(ref,revision)
);
INSERT INTO humidity_samples_v2 (sample, loan, loan_revision, observed_at, basis_points)
    SELECT sample, loan, loan_revision, observed_at * 1000, basis_points FROM humidity_samples;
DROP TABLE humidity_samples;
ALTER TABLE humidity_samples_v2 RENAME TO humidity_samples;
CREATE INDEX humidity_by_current_loan ON humidity_samples(loan,loan_revision,observed_at DESC);

-- 两柜合订一趟交接车；借单顺序由起始时刻确定，借单对天然只能排一次。
CREATE TABLE handover_trips (
    ref TEXT NOT NULL CHECK(length(ref) BETWEEN 1 AND 80),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    source TEXT NOT NULL CHECK(length(source) BETWEEN 1 AND 80),
    giver_loan TEXT NOT NULL,
    giver_revision INTEGER NOT NULL,
    receiver_loan TEXT NOT NULL,
    receiver_revision INTEGER NOT NULL,
    logger_ref TEXT NOT NULL,
    giver_cabinet TEXT NOT NULL,
    receiver_cabinet TEXT NOT NULL,
    overlap_start INTEGER NOT NULL CHECK (overlap_start BETWEEN 0 AND 4102444800000),
    overlap_end INTEGER NOT NULL CHECK (overlap_end BETWEEN 1 AND 4102444800000),
    trip TEXT NOT NULL CHECK (trip IN ('early', 'late')),
    handover_at INTEGER NOT NULL CHECK (handover_at BETWEEN 0 AND 4102444800000),
    PRIMARY KEY (giver_loan, receiver_loan),
    CHECK (giver_loan < receiver_loan),
    CHECK (overlap_start < overlap_end),
    CHECK (overlap_start < handover_at AND handover_at < overlap_end),
    CHECK (handover_at % 1000 = 800),
    FOREIGN KEY (giver_loan,giver_revision) REFERENCES loans_revisions(ref,revision),
    FOREIGN KEY (receiver_loan,receiver_revision) REFERENCES loans_revisions(ref,revision)
);
CREATE UNIQUE INDEX handover_references ON handover_trips(ref);
CREATE INDEX handover_by_giver ON handover_trips(giver_loan);
CREATE INDEX handover_by_receiver ON handover_trips(receiver_loan);

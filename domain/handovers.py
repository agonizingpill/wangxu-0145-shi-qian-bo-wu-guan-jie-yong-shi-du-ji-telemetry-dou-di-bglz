"""两柜合订交接车 · 同一台湿度计跨柜交接的确定性排程与借单认领。"""
from domain.contract import require_int, require_text
from domain import loans as loans_module
from runtime.errors import BusinessError

SLOT_MILLISECONDS = 800
MILLISECONDS = 1000


def current_for_loan(conn, loan_ref):
    return conn.execute(
        "SELECT * FROM handover_trips WHERE giver_loan=? OR receiver_loan=?",
        (loan_ref, loan_ref),
    ).fetchone()


def current(conn, reference):
    return conn.execute("SELECT * FROM handover_trips WHERE ref=?", (reference,)).fetchone()


def _slot_for(trip, overlap_start, overlap_end):
    """早车取重叠窗内最早的整秒后 800 毫秒，晚车取最晚的同槽位。"""
    if trip == "early":
        base_second = overlap_start // MILLISECONDS
        candidate = base_second * MILLISECONDS + SLOT_MILLISECONDS
        if candidate <= overlap_start:
            candidate += MILLISECONDS
    elif trip == "late":
        base_second = (overlap_end - 1) // MILLISECONDS
        candidate = base_second * MILLISECONDS + SLOT_MILLISECONDS
        if candidate >= overlap_end:
            candidate -= MILLISECONDS
    else:
        raise BusinessError("Trip must be early or late", 400, code="invalid_field")
    if not overlap_start < candidate < overlap_end:
        raise BusinessError("Overlap window contains no whole-second 800ms arrival slot", code="no_handover_slot")
    return candidate


def _roles(first, second):
    """交柜前的读数归先开口的甲柜；角色按借单起始时刻确定，与提交顺序无关。"""
    if first["first_at"] != second["first_at"]:
        giver, receiver = sorted((first, second), key=lambda loan: loan["first_at"])
    else:
        giver, receiver = sorted((first, second), key=lambda loan: loan["ref"])
    return giver, receiver


def book(conn, body, role):
    first_ref = require_text(body, "first_loan", limit=80)
    second_ref = require_text(body, "second_loan", limit=80)
    reference = require_text(body, "ref", limit=80)
    source = require_text(body, "source", limit=80, default=role)
    trip = require_text(body, "trip", limit=12)
    if first_ref == second_ref:
        raise BusinessError("A handover needs two distinct loan slips", code="invalid_handover_pair")
    first = loans_module.read_live(conn, first_ref)
    second = loans_module.read_live(conn, second_ref)
    if first is None or second is None:
        raise BusinessError("Unavailable logger loan reference", 409, code="stale_reference")
    if not first["active"] or not second["active"]:
        raise BusinessError("Only active loans can be scheduled for a handover", code="inactive_loan")
    if first["loggers_ref"] != second["loggers_ref"]:
        raise BusinessError("Two loans must share the same humidity logger", code="logger_mismatch")
    if first["cabinets_ref"] == second["cabinets_ref"]:
        raise BusinessError("A handover must move the logger between different cabinets", code="same_cabinet")
    overlap_start = max(first["first_at"], second["first_at"]) * MILLISECONDS
    overlap_end = min(first["last_at"], second["last_at"]) * MILLISECONDS
    if overlap_start >= overlap_end:
        raise BusinessError("Loan application windows do not overlap", code="non_overlapping_loans")
    giver, receiver = _roles(first, second)
    # 存储按借单号规范化排序，使借单对的主键与提交顺序无关。
    low, high = sorted((giver, receiver), key=lambda loan: loan["ref"])
    # 两张借单各自只能认领先一次交接，重复合订返回同一趟车，绝不另派车次。
    for loan_ref in (giver["ref"], receiver["ref"]):
        existing = current_for_loan(conn, loan_ref)
        if existing is not None and not (
            existing["giver_loan"] == low["ref"] and existing["receiver_loan"] == high["ref"]
        ):
            raise BusinessError("Loan is already bound to another handover trip", code="handover_conflict")
    prior = current(conn, reference)
    if prior is not None:
        if (prior["giver_loan"], prior["receiver_loan"]) != (low["ref"], high["ref"]):
            raise BusinessError("Handover reference is reserved by another loan pair", code="handover_conflict")
        return dict(prior)
    paired = conn.execute(
        "SELECT * FROM handover_trips WHERE giver_loan=? AND receiver_loan=?",
        (low["ref"], high["ref"]),
    ).fetchone()
    if paired is not None:
        return dict(paired)
    handover_at = _slot_for(trip, overlap_start, overlap_end)
    conn.execute(
        """INSERT INTO handover_trips
        (ref, source, giver_loan, giver_revision, receiver_loan, receiver_revision,
         logger_ref, giver_cabinet, receiver_cabinet, overlap_start, overlap_end, trip, handover_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            reference, source, low["ref"], low["revision"], high["ref"], high["revision"],
            giver["loggers_ref"], giver["cabinets_ref"], receiver["cabinets_ref"],
            overlap_start, overlap_end, trip, handover_at,
        ),
    )
    return dict(current(conn, reference))


def inspect(conn, body, role):
    loan_ref = require_text(body, "loan", limit=80)
    if loans_module.current(conn, loan_ref) is None:
        raise BusinessError("Reference does not exist", 404, code="not_found")
    row = current_for_loan(conn, loan_ref)
    if row is None:
        raise BusinessError("Loan has no handover trip", 404, code="not_found")
    result = dict(row)
    result["status"] = "current"
    result["claimed_role"] = "giver" if row["giver_loan"] == loan_ref else "receiver"
    return result


def available(conn, body, role):
    cursor = require_text(body, "after", limit=80, default="", allow_empty=True)
    limit = require_int(body, "limit", 1, 100, default=25)
    rows = conn.execute(
        "SELECT * FROM handover_trips WHERE ref>? ORDER BY ref LIMIT ?",
        (cursor, limit),
    ).fetchall()
    entries = [dict(row) for row in rows]
    return {"entries": entries, "after": entries[-1]["ref"] if len(entries) == limit else None}

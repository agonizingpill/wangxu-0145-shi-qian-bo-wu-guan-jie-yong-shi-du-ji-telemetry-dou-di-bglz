"""Convert humidity readings only within the current approved recorder loan."""
from dataclasses import dataclass
from datetime import datetime
from statistics import median

from domain import cabinets, loans, loggers, rosters, schemas, handovers
from domain.contract import require_int, require_text
from runtime.errors import BusinessError

UNITS={1:('pct',100),2:('bp',1),3:('ppm',0.01)}
MILLISECONDS = 1000


@dataclass(frozen=True)
class Context:
    cabinet: dict
    loan: dict
    logger: dict
    schema: dict
    roster: dict


def epoch(raw):
    """Parse a zoned ISO timestamp into epoch milliseconds; second precision still accepted."""
    try:
        value=datetime.fromisoformat(raw)
        if value.utcoffset() is not None:
            return int(value.timestamp()*MILLISECONDS)
    except (ValueError,OSError,OverflowError):
        pass
    return None


def at_loan(conn, roster_ref):
    roster=rosters.read_live(conn,roster_ref)
    if not roster:
        return None
    schema=schemas.read_live(conn,roster['schemas_ref'])
    loan=loans.read_live(conn,schema['loans_ref'])
    if not loan['active'] or loan['cabinets_ref']!=roster['cabinets_ref']:
        return None
    cabinet=cabinets.read_live(conn,loan['cabinets_ref'])
    logger=loggers.read_live(conn,loan['loggers_ref'])
    return Context(cabinet,loan,logger,schema,roster)


def handover_bounds(conn, context):
    """Return the half-open interval [lower, upper) this loan may claim, in epoch milliseconds."""
    lower = context.loan['first_at'] * MILLISECONDS
    upper = context.loan['last_at'] * MILLISECONDS
    trip = handovers.current_for_loan(conn, context.loan['ref'])
    if trip is not None:
        if trip['giver_loan'] == context.loan['ref']:
            # 交柜前的读数归甲柜：[first_at, handover_at)
            upper = min(upper, trip['handover_at'])
        else:
            # 交柜当刻起归乙柜：[handover_at, last_at)
            lower = max(lower, trip['handover_at'])
    return lower, upper


def overlaps_reloan(conn, context, stamp_ms):
    """A raw overlap is ambiguous unless the two loans have booked the shared handover trip."""
    stamp_second = stamp_ms // MILLISECONDS
    own_trip = handovers.current_for_loan(conn, context.loan['ref'])
    overlapping=conn.execute('''SELECT ref FROM loans_current WHERE loggers_ref=? AND first_at<=? AND last_at>?
        AND cabinets_ref!=? AND active=1 AND withdrawn=0''',
       (context.logger['ref'],stamp_second,stamp_second,context.cabinet['ref']))
    for row in overlapping:
        if loans.read_live(conn,row['ref']) is None:
            continue
        other_trip = handovers.current_for_loan(conn, row['ref'])
        shared = own_trip is not None and other_trip is not None and other_trip['ref'] == own_trip['ref']
        if not shared:
            return True
    return False


def ingest(conn,body,role):
    ref=require_text(body,'sample',limit=80)
    desk=require_text(body,'roster',limit=80)
    device=require_text(body,'logger',limit=80)
    cabinet=require_text(body,'cabinet',limit=80)
    unit=require_text(body,'unit',limit=12)
    stamp=epoch(require_text(body,'observed_at',limit=32))
    raw=require_int(body,'value',0,1_000_000)
    context=at_loan(conn,desk)
    if stamp is None:
        raise BusinessError('Telemetry timestamp requires a timezone',400,code='invalid_sample_time')
    if context is None or context.logger['ref']!=device or context.cabinet['ref']!=cabinet:
        raise BusinessError('Reading does not belong to a unique active cabinet loan',code='loan_mismatch')
    lower, upper = handover_bounds(conn, context)
    if not lower <= stamp < upper or overlaps_reloan(conn,context,stamp):
        raise BusinessError('Reading does not belong to a unique active cabinet loan',code='loan_mismatch')
    expected,multiplier=UNITS[context.logger['protocol']]
    measured=raw*multiplier
    if unit!=expected or measured>10000:
        raise BusinessError('Reading does not match the active recorder unit',code='incompatible_sample')
    basis=round(measured*context.logger['scale_bp']/10_000+context.logger['offset_bp'])
    if not 0<=basis<=10000:
        raise BusinessError('Calibrated reading is implausible',code='implausible_sample')
    values=(ref,context.loan['ref'],context.loan['revision'],stamp,basis)
    old=conn.execute('SELECT * FROM humidity_samples WHERE sample=?',(ref,)).fetchone()
    if old is not None and tuple(old)!=values:
        raise BusinessError('Telemetry ID is tied to a different source payload',code='sample_collision')
    conn.execute('INSERT OR IGNORE INTO humidity_samples VALUES(?,?,?,?,?)',values)
    return {'status':'duplicate' if old else 'recorded','sample':ref,'rh_basis_points':basis,'loan_revision':context.loan['revision']}


def fallback(context,reason,count=0):
    return {'status':'fallback','reason':reason,'percent_rh':context.roster['conservative_rh'],
            'decision':'manual_review','contract_version':context.schema['request_version'],
            'quorum_observed':count}


def online(conn,body,role):
    key=require_text(body,'roster',limit=80)
    version=require_int(body,'read_version',1,3)
    as_of=epoch(require_text(body,'as_of',limit=32))
    if as_of is None:
        return {'status':'needs_review','reason':'invalid_read_clock'}
    context=at_loan(conn,key)
    if context is None:
        return {'status':'unavailable','reason':'inactive_conservation_loan'}
    lower_bounds, upper_bounds = handover_bounds(conn, context)
    if not lower_bounds <= as_of < upper_bounds or overlaps_reloan(conn,context,as_of):
        return fallback(context,'ambiguous_or_inactive_assignment')
    if version!=context.schema['request_version']:
        return fallback(context,'contract_version_mismatch')
    window_seconds=context.schema['expiry_minutes']*60
    window_lower=as_of-window_seconds*MILLISECONDS
    # 窗口被认领区间截断时直接采用区间起点（整秒或 .800），避免亚秒下界漏掉整秒样本。
    lower = lower_bounds if window_lower < lower_bounds else window_lower
    rows=conn.execute('''SELECT observed_at,basis_points FROM humidity_samples
        WHERE loan=? AND loan_revision=? AND observed_at BETWEEN ? AND ? ORDER BY observed_at DESC,sample LIMIT 200''',
        (context.loan['ref'],context.loan['revision'],lower,as_of))
    values={row['observed_at']:row['basis_points'] for row in rows
            if lower_bounds <= row['observed_at'] < upper_bounds
            and not overlaps_reloan(conn,context,row['observed_at'])}
    if len(values)<context.schema['quorum']:
        return fallback(context,'insufficient_current_telemetry',len(values))
    if max(values.values())-min(values.values())>context.roster['max_disagreement_bp']:
        return fallback(context,'sensor_spread_exceeded',len(values))
    humidity=median(values.values())/100.0
    safe=context.cabinet['floor_rh']<=humidity<=context.cabinet['ceil_rh']
    return {'status':'projected','percent_rh':humidity,'decision':'within_band' if safe else 'inspect_cabinet',
            'quorum_observed':len(values),'contract_version':version,'loan_revision':context.loan['revision'],
            'logger_revision':context.logger['revision'],'cabinet_revision':context.cabinet['revision']}

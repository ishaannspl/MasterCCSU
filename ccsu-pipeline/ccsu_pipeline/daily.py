"""Bounded retries of unavailable editions; successful publishers are kept."""
import asyncio
from datetime import datetime

from .common import IST, atomic_json

def failure_kind(exc):
    text=str(exc).lower()
    if isinstance(exc,PermissionError) or 'saved session required' in text:
        return 'access_required'
    if any(s in text for s in ('edition unavailable','edition date mismatch','no edition pages','resource unavailable (404)')):
        return 'edition_unavailable'
    if any(s in text for s in ('temporarily unavailable','timed out','timeout','net::err_','connection reset','connection closed')):
        return 'temporary_failure'
    return 'adapter_error'

async def collect_with_retries(collector,publications,date,status_path,max_attempts=4,
                              retry_delay=300,cutoff=None,sleep=asyncio.sleep,now=None,no_retry=()):
    if not 1<=max_attempts<=6:raise ValueError('Daily collection allows one to six attempts')
    if not 0<=retry_delay<=1800:raise ValueError('Retry delay must be between zero and 1800 seconds')
    if not publications or len(publications)!=len(set(publications)):raise ValueError('Choose distinct publications')
    now=now or (lambda:datetime.now(IST))
    latest={};history=[];stop_reason=None
    def save(stage,**extra):
        atomic_json(status_path,{'date':date,'stage':stage,'updated_at':now().isoformat(),
                    'attempts':history,'publications':[latest[k] for k in publications if k in latest],**extra})
    pending=list(publications)
    save('collecting')
    for attempt in range(1,max_attempts+1):
        async def one(key):
            result=await collector(key)
            latest[key]={'publication':key,'status':result['status'],'pages':len(result['pages']),
                         'failure_kind':result.get('failure_kind'),'error':result.get('error')}
            history.append({'publication':key,'attempt':attempt,'finished_at':now().isoformat(),**latest[key]})
            save('collecting')
            return key,result
        pairs=await asyncio.gather(*(one(k) for k in pending))
        if attempt==1:collections=dict(pairs)
        else:collections.update(pairs)
        pending=[k for k in publications if collections[k]['status']!='collected'
                 and collections[k].get('failure_kind') in ('edition_unavailable','temporary_failure')]
        # An optional edition that is late or down never makes the run wait; it is retried only while something required is also waiting.
        if not [k for k in pending if k not in no_retry] or attempt==max_attempts:break
        if cutoff and now().timestamp()+retry_delay>=cutoff.timestamp():
            stop_reason='retry_cutoff_reached'
            break
        save('waiting_for_editions',retry_publications=pending,retry_delay_seconds=retry_delay)
        await sleep(retry_delay)
    save('collection_finished',stop_reason=stop_reason)
    return [collections[k] for k in publications]

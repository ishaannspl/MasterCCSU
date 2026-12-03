"""Shared local quota reservations. Persist attempts before transmitting requests.

A rolling 24-hour cap is intentionally stricter than a provider calendar day.
All workers for one API project must use the same ledger on the same host/filesystem.
"""
from contextlib import contextmanager
import math
import os
from pathlib import Path
import time

from .common import atomic_json, read_json


@contextmanager
def ledger_lock(path):
    lock = Path(str(path) + '.lock')
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(200):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            time.sleep(.05)
    else:
        raise RuntimeError('Reviewer quota ledger locked; check its owner process before removing a stale lock')
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(str(os.getpid()))
        yield
    finally:
        lock.unlink(missing_ok=True)


class RequestGovernor:
    def __init__(self, cfg, clock=time.time, sleep=time.sleep):
        self.path = Path(cfg['quota_file'])
        self.rpm = cfg['requests_per_minute']
        self.cap = cfg['max_requests_per_24h']
        self.tpm = cfg.get('input_tokens_per_minute')
        self.max_wait = cfg['max_quota_wait_seconds']
        self.clock, self.sleep = clock, sleep

    def state(self, now):
        state = read_json(self.path) if self.path.exists() else dict(version=1, events=[], not_before=0)
        if state.get('version') != 1 or type(state.get('events')) is not list:
            raise ValueError('Invalid reviewer quota ledger; refusing to reset usage')
        for event in state['events']:
            if (type(event) is not dict or type(event.get('at')) not in (int, float)
                    or not math.isfinite(event['at']) or type(event.get('input_tokens')) is not int
                    or event['input_tokens'] < 0):
                raise ValueError('Invalid reviewer quota event; refusing to reset usage')
            if event['at'] > now + 1:
                raise RuntimeError('Reviewer quota clock moved backwards; usage cannot be safely calculated')
        if type(state.get('not_before')) not in (int, float) or not math.isfinite(state['not_before']):
            raise ValueError('Invalid reviewer quota cooldown')
        state['events'] = [event for event in state['events'] if event['at'] > now - 86400]
        return state

    def reserve(self, input_tokens=0):
        if type(input_tokens) is not int or input_tokens < 0:
            raise ValueError('Invalid reviewer token reservation')
        if self.tpm is not None and input_tokens > self.tpm:
            raise RuntimeError('Reviewer request exceeds the configured input-token/minute limit; keep pending')
        started = self.clock()
        while True:
            now = self.clock()
            with ledger_lock(self.path):
                state = self.state(now)
                events = state['events']
                if len(events) >= self.cap:
                    raise RuntimeError('Reviewer rolling 24-hour request budget exhausted; keep pending')
                recent = [event for event in events if event['at'] > now - 60]
                wait_until = max(state['not_before'], max((e['at'] for e in events), default=now-60) + 60/self.rpm)
                if self.tpm is not None:
                    total = sum(e['input_tokens'] for e in recent) + input_tokens
                    for event in sorted(recent, key=lambda e: e['at']):
                        if total <= self.tpm:
                            break
                        total -= event['input_tokens']
                        wait_until = max(wait_until, event['at'] + 60.01)
                delay = max(0, wait_until - now)
                if delay <= .0001:
                    events.append(dict(at=now, input_tokens=input_tokens))
                    atomic_json(self.path, state)
                    return
            if self.clock() - started + delay > self.max_wait:
                raise RuntimeError('Reviewer quota wait limit reached; keep pending and resume later')
            self.sleep(min(delay, 1))

    def cooldown(self, seconds):
        with ledger_lock(self.path):
            now = self.clock()
            state = self.state(now)
            state['not_before'] = max(state['not_before'], now + seconds)
            atomic_json(self.path, state)

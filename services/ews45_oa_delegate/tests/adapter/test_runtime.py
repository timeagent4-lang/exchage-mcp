import asyncio
from pathlib import Path

import pytest

from ews_oa.identity import Identity
from ews_oa.runtime import Runtime, ScopedAliaser
from ews_oa.settings import ServiceSettings
from ews_oa.errors import AdapterError


def config(tmp_path, **changes):
    values = dict(service_user='svc', service_password='test',
                  server_url='https://exchange.example.com/EWS/Exchange.asmx',
                  oa_timeout=20, data_dir=tmp_path)
    values.update(changes)
    return ServiceSettings(**values)


def test_short_handles_cannot_cross_mailboxes(tmp_path):
    a = ScopedAliaser(tmp_path/'a', 'a'*64)
    b = ScopedAliaser(tmp_path/'b', 'b'*64)
    one, two = a.alias_for('raw-a', 'm'), b.alias_for('raw-b', 'm')
    assert one != two and a.resolve(one) == 'raw-a' and b.resolve(two) == 'raw-b'
    with pytest.raises(AdapterError):
        a.resolve(two)
    assert a.resolve('AAMK-raw-long-id') == 'AAMK-raw-long-id'
    assert a.resolve('f:inbox') == 'f:inbox'


@pytest.mark.asyncio
async def test_contexts_and_counters_are_independent(tmp_path):
    runtime = Runtime(config(tmp_path))
    a, b = Identity('A', '甲', 'a@example.com'), Identity('B', '乙', 'b@example.com')
    try:
        async with runtime.lease(a) as ca, runtime.lease(b) as cb:
            assert ca is not cb and ca.gateway is not cb.gateway
            assert ca.settings.ews_email == a.email and cb.settings.ews_email == b.email
            assert ca.settings.data_dir != cb.settings.data_dir
            assert ca.cache is cb.cache is None
            ca.bump('test')
            assert cb.counters == {}
            async with runtime.lease(a) as same:
                assert same is ca
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_capacity_does_not_evict_a_leased_mailbox(tmp_path):
    runtime = Runtime(config(tmp_path, max_contexts=1))
    try:
        async with runtime.lease(Identity('A','甲','a@example.com')):
            with pytest.raises(AdapterError) as exc:
                async with runtime.lease(Identity('B','乙','b@example.com')):
                    pass
            assert exc.value.code == 'BUSY'
    finally:
        await runtime.close()

"""Business-test boundary only; isolation is tested with real DelegateGateway."""


class ScopedFetchStub:
    def fetch_scoped(self, account, raw_ids, *, kind='mail', only_fields=None):
        return list(account.fetch([(value, None) for value in raw_ids], only_fields=only_fields))

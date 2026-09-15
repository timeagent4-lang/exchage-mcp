"""Public errors contain fixed codes, never upstream exception text."""


class AdapterError(Exception):
    def __init__(self, code: str, stage: str = 'validation'):
        self.code = code
        self.stage = stage
        super().__init__(code)


class ScopeError(AdapterError):
    def __init__(self, code='ITEM_OUT_OF_SCOPE'):
        super().__init__(code, 'scope')


class OperationBlocked(AdapterError):
    def __init__(self, code='OPERATION_BLOCKED'):
        super().__init__(code, 'confirmation')

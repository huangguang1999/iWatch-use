"""Errors preserve whether an action may have reached the device."""


class WatchError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.data = {"code": code, "message": message, **details}
        self.data.setdefault("uncertain", False)


def reject(code, message, **details):
    raise WatchError(code, message, action_executed=False, **details)

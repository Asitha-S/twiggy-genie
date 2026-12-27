class AppError(Exception):
    """A failure the caller can act on. REST and MCP both turn it into JSON."""

    def __init__(self, code: str, message: str, hint: str = "", **details):
        super().__init__(message)
        self.code, self.message, self.hint, self.details = code, message, hint, details

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "hint": self.hint, **self.details}

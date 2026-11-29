class AppError(Exception):
    """An expected, explainable failure with a machine-readable code.
    Tools and services both raise it; the tool runner turns it into an error result."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
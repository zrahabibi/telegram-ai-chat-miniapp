from typing import Optional


class AIServiceError(Exception):
    """Controlled AI error carrying a safe user-facing message."""

    def __init__(
        self,
        code: str,
        user_message: str,
        retryable: bool = True,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message
        self.retryable = retryable
        self.status_code = status_code

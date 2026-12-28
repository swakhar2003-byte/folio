class DocumentError(Exception):
    """Expected document-processing error safe to report to an API client."""

    def __init__(self, message: str, *, code: str = "document_error") -> None:
        super().__init__(message)
        self.code = code


class DependencyUnavailable(DocumentError):
    def __init__(self, dependency: str, detail: str | None = None) -> None:
        message = f"Required dependency is unavailable: {dependency}"
        if detail:
            message = f"{message} ({detail})"
        super().__init__(message, code="dependency_unavailable")

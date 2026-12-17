"""Hierarchia wyjatkow dla ChomikManager."""


class ChomikError(RuntimeError):
    """Bazowy blad operacji na chomikuj.pl."""


class AuthError(ChomikError):
    """Blad logowania lub autoryzacji sesji."""


class CloudflareChallengeError(ChomikError):
    """Zadanie zostalo zablokowane przez wyzwanie Cloudflare."""


class PasswordRequiredError(ChomikError):
    """Konto lub folder wymaga podania hasla."""

    def __init__(self, kind, identifier, message=""):
        super().__init__(message or f"Wymagane haslo ({kind}): {identifier}")
        self.kind = kind
        self.identifier = str(identifier)


class FolderNotFoundError(ChomikError):
    """Nie znaleziono wskazanego folderu lub sciezki."""


class ApiRequestError(ChomikError):
    """Blad odpowiedzi HTTP / API."""

    def __init__(self, status, code=None, message="", body=""):
        super().__init__(message or f"HTTP {status}")
        self.status = status
        self.code = code
        self.body = body

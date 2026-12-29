"""Only these messages may cross the client boundary."""


class NexusError(ValueError):
    """A safe, user-facing diagnostic without payloads, secrets or upstream text."""

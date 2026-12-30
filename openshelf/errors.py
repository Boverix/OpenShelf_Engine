class OpenShelfError(Exception):
    """An expected failure whose message can be shown to the operator."""


class NotFoundError(OpenShelfError):
    """The thing asked for does not exist."""


class ResourceError(OpenShelfError):
    """A configured disk limit or reserve would be violated."""

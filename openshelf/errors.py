class OpenShelfError(Exception):
    """An expected failure whose message can be shown to the operator."""


class ResourceError(OpenShelfError):
    """A configured disk limit or reserve would be violated."""

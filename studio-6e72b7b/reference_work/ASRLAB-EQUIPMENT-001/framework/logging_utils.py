"""Small operational logs limited to controller-selected fields."""


def request_failure(logger, error):
    logger.error("Request handler failed (%s)", type(error).__name__)

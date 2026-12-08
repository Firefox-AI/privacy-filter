import logging
import sys

from loguru import logger

from privacy_filter.core.config import env

# Remove existing handlers
for handler in logging.root.handlers[:]:
    logging.root.removeHandler(handler)


class InterceptHandler(logging.Handler):
    def emit(self, record):
        # Get corresponding Loguru level
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        # Find caller to get correct stack depth
        frame, depth = logging.currentframe(), 2
        while frame.f_back and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )


def setup_logger():
    loggers = (
        "asyncio",
        "fastapi",
        "sentry_sdk",
        "uvicorn",
        "uvicorn.access",
        "uvicorn.asgi",
        "uvicorn.lifespan",
        "uvicorn.server",
        "uvicorn.protocols.http",
        "uvicorn.protocols.websockets",
        "uvicorn.error",
    )

    for logger_name in loggers:
        logging_logger = logging.getLogger(logger_name)
        logging_logger.handlers = []
        logging_logger.propagate = True

    logging.basicConfig(
        handlers=[InterceptHandler()],
        level=getattr(logging, env.LOGURU_LEVEL.upper(), logging.INFO),
    )

    logger.remove()
    if env.LOG_JSON:
        # Log to stdout for GKE compatibility
        logger.add(
            sys.stdout,
            level=env.LOGURU_LEVEL.upper(),
            serialize=True,
            backtrace=True,
            diagnose=False,
        )
    else:
        # Pretty, colorized output for local development
        logger.add(
            env.LOG_FILE,
            rotation=env.LOG_ROTATION,
            compression=env.LOG_COMPRESSION,
            level=env.LOGURU_LEVEL,
            backtrace=True,
            diagnose=False,
        )

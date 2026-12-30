import ctypes
import os
import resource
import signal
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from pydantic import ValidationError

from app.schemas.ingestion import ParserConfig
from app.services.ingestion.parser import MAX_OUTPUT_BYTES, MESSAGES, IngestionError, PyMuPDFParser

ERROR_CODES = {name: index for index, name in enumerate(MESSAGES, 10)}


def limits(config: ParserConfig, parent: int) -> None:
    if sys.platform == "linux":
        # Also terminate the parser if Celery hard-kills the task process.
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
            raise IngestionError("worker_interrupted")
        memory = config.memory_mib * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (config.timeout_seconds, config.timeout_seconds + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def main() -> int:
    source, target, encoded, parent, expected_version, artifacts = sys.argv[1:]
    try:
        config = ParserConfig.model_validate_json(encoded)
        limits(config, int(parent))
        package = "docling-slim" if config.provider == "docling" else "pymupdf"
        if version(package) != expected_version:
            raise IngestionError("parser_unavailable")
        if config.provider == "docling":
            from app.services.ingestion.docling_parser import DoclingParser

            parser = DoclingParser(Path(artifacts))
        else:
            parser = PyMuPDFParser()
        result = parser.parse(Path(source), config)
        Path(target).write_text(result.model_dump_json(), encoding="utf-8")
    except IngestionError as error:
        return ERROR_CODES[error.code]
    except (PackageNotFoundError, ImportError):
        return ERROR_CODES["parser_unavailable"]
    except (MemoryError, OSError):
        return ERROR_CODES["resource_limit"]
    except ValidationError:
        return ERROR_CODES["invalid_representation"]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""TEST-ONLY: ``python -m tests.worker_launcher [worker flags]`` runs the REAL ``app.worker.main``
as an OS process over a disposable local PostgreSQL cluster, with a scripted provider that takes
``IT_MODEL_SECONDS`` to answer (a stand-in for a slow provider; nothing leaves the machine).

It changes exactly two things the throwaway cluster cannot provide, inside this process only: the
engine (plain, to 127.0.0.1, not the Supabase pooler) and the provider table (``scripted``). The
composition root, dispatcher, runner, heartbeat and signal handling are the production ones."""

import os
import sys
import time

from sqlalchemy import create_engine

from app.execution.runtime import build_runtime
from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.contracts import ModelRequest, ModelResponse, Usage
from app.worker import main


class SlowProvider:
    name = "scripted"

    def complete(self, request: ModelRequest) -> ModelResponse:
        time.sleep(float(os.environ["IT_MODEL_SECONDS"]))
        return ModelResponse(
            text="done",
            stop_reason="end_turn",
            usage=Usage(input_tokens=11, output_tokens=7),
            model="m-nano",
        )


def run() -> int:
    SUPPORTED_PROVIDERS["scripted"] = lambda key: SlowProvider()
    engine = create_engine(
        f"postgresql+psycopg://nexoro_app:{os.environ['IT_PG_PASSWORD']}"
        f"@127.0.0.1:{os.environ['IT_PG_PORT']}/{os.environ['IT_PG_DATABASE']}",
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=0,
        connect_args={"connect_timeout": 2},
    )
    runtime = build_runtime(dict(os.environ), engine, worker=os.environ["IT_WORKER_NAME"])
    return main(sys.argv[1:], runtime=runtime)


if __name__ == "__main__":
    sys.exit(run())

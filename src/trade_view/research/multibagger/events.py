from __future__ import annotations
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class EventEmitter:
    run_id: str
    log_path: str | None = None
    db_sink: object | None = None

    def emit(self, stage: str, level: str, event: str, message: str = '', payload: dict | None = None):
        obj = {
            'ts': now_utc().isoformat(timespec='milliseconds'),
            'run_id': self.run_id,
            'stage': stage,
            'level': level,
            'event': event,
            'message': message,
            'payload': payload or {},
        }
        line = json.dumps(obj, ensure_ascii=False)
        print(line, flush=True)
        if self.log_path:
            Path(self.log_path).parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, 'a', encoding='utf-8') as f:
                f.write(line + "\n")
        if self.db_sink is not None:
            self.db_sink(obj)

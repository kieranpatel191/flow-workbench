"""验收：`studio watch` 能在 1 秒内看到 gflow 数据库里的任务变化。不联网、不扣点。

用法：uv run python scripts/smoke_watch.py
在临时 GFLOW_CLI_HOME 里用 gflow 自己的 DataStore 建库，模拟一个队列任务走完各阶段，
同时运行 `studio watch` 子进程，测每次变化从写入到打印的延迟。
"""

import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

home = Path(tempfile.mkdtemp())
os.environ["GFLOW_CLI_HOME"] = str(home)

from gflow_cli.config import get_settings  # noqa: E402
from gflow_cli.data.repository import DataRepository  # noqa: E402
from gflow_cli.data.store import DataStore  # noqa: E402
from gflow_cli.worker.queue import QueueRepository  # noqa: E402

db = get_settings().resolved_db_path()
with DataStore.open(db) as s0:  # 先建库（跑迁移），并建好账号行（队列表有外键）
    DataRepository(s0).upsert_profile("default", home / "profiles" / "default")

proc = subprocess.Popen([sys.executable, "-m", "studio.cli", "watch", "--interval", "0.3"],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                        env={**os.environ, "PYTHONUNBUFFERED": "1"})
import atexit  # noqa: E402

atexit.register(proc.kill)
lines: list[tuple[float, str]] = []
threading.Thread(target=lambda: [lines.append((time.time(), ln.rstrip())) for ln in proc.stdout], daemon=True).start()
time.sleep(1.5)

steps = []
with DataStore.open(db) as store:
    q = QueueRepository(store)
    t0 = time.time(); q.enqueue_task("demo-1", "default", "t2v", {"prompt": "雪地里的红狐抬头看极光", "model": "omni-1.2-flash"}); steps.append(("排队", t0))
    time.sleep(1.2)
    t0 = time.time(); store.conn.execute("UPDATE generation_queue SET status='processing' WHERE task_id='demo-1'"); store.conn.commit(); steps.append(("准备", t0))
    time.sleep(1.2)
    t0 = time.time(); q.update_checkpoint("demo-1", claimant="w", phase="submit_attempted", may_have_spent=True); steps.append(("已提交", t0))
    time.sleep(1.2)
    t0 = time.time(); q.update_checkpoint("demo-1", claimant="w", phase="remote_started", may_have_spent=True); steps.append(("生成中", t0))
    time.sleep(1.2)
    t0 = time.time(); store.conn.execute("UPDATE generation_queue SET status='completed' WHERE task_id='demo-1'"); store.conn.commit(); steps.append(("完成", t0))
    time.sleep(1.2)

proc.terminate()
print("—— studio watch 输出 ——")
for _, ln in lines:
    print(ln)
print("—— 延迟 ——")
worst = 0.0
for name, t0 in steps:
    hit = next((t for t, ln in lines if t >= t0 and (name in ln.split("→")[-1] if "→" in ln else name in ln)), None)
    lat = (hit - t0) if hit else None
    worst = max(worst, lat or 99)
    print(f"{name}: {'%.2f 秒' % lat if lat is not None else '没看到'}")
print("通过" if worst <= 1.0 else "不通过", f"（最慢 {worst:.2f} 秒）")

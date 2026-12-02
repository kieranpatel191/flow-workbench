"""零扣点核价与余额查询：全部走 gflow CLI --json，并带内存缓存。

安全约束：
- 视频核价命令永远硬编码 `--max-credits 0 --json`，绝不采用调用方传入的 max_credits；
- 只有在退出码为 45、JSON error.charged == "no" 且 error.quoted 为整数时才视为有效报价；
- 退出码为 0 或 charged 不是 "no" 时，记 error 日志并返回 source="error" 与 charged 原值。
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

import structlog

from studio.engine import gflow_bin

log = structlog.get_logger(__name__)

QUOTE_TTL_S = 600.0
BALANCE_TTL_S = 600.0   # 余额 10 分钟内复用：每读一次 gflow 都可能要开一次浏览器
_SUBPROCESS_TIMEOUT_S = 120.0
_CREDIT_CAP_EXIT_CODE = 45
_DEFAULT_QUOTE_PROMPT = "quote"

_VALID_VIDEO_MODES: frozenset[str] = frozenset({"t2v", "i2v", "r2v"})

# 对齐 gflow_cli/cli_models.py::_VIDEO_CLI_MODELS 与 api/video.py::_VIDEO_MODEL_FROM_CLI：
# MCP 接口和 /api/models 接受下划线枚举名（如 omni_1_2_flash、veo_3_1_lite），
# 而 CLI `gflow video <mode> --model` 的 click.Choice 只接受短横线别名。
_VIDEO_CLI_MODELS: frozenset[str] = frozenset(
    {
        "omni-flash",
        "omni-1.2-flash",
        "omni-1.2",
        "veo-lite",
        "veo-fast",
        "veo-quality",
        "veo-lite-lp",
    }
)
_MODEL_TO_CLI: dict[str, str] = {
    "omni_flash": "omni-flash",
    "omni": "omni-flash",
    "flash": "omni-flash",
    "omni_1_2_flash": "omni-1.2-flash",
    "omni_1.2_flash": "omni-1.2-flash",
    "omni_1.2": "omni-1.2",
    "veo_3_1_lite": "veo-lite",
    "veo_lite": "veo-lite",
    "lite": "veo-lite",
    "veo_3_1_fast": "veo-fast",
    "veo_fast": "veo-fast",
    "fast": "veo-fast",
    "veo_3_1_quality": "veo-quality",
    "veo_quality": "veo-quality",
    "quality": "veo-quality",
    "veo_3_1_lite_lower_priority": "veo-lite-lp",
    "veo_lite_lp": "veo-lite-lp",
    "lite_lp": "veo-lite-lp",
    "lower_priority": "veo-lite-lp",
}

_KNOWN_VIDEO_ARGS: frozenset[str] = frozenset(
    {
        "prompt",
        "mode",
        "model",
        "duration",
        "resolution",
        "aspect",
        "count",
        "initial_frame",
        "end_frame",
        "reference_images",
        "source",       # 延长：被延长的视频（Flow 媒体 UUID 或本地文件）
    }
)

RunFn = Callable[..., Awaitable[tuple[int, str, str]]]


def _iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_json_dict(raw: str) -> dict[str, Any] | None:
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_model(value: str) -> str:
    stripped = value.strip()
    if stripped in _VIDEO_CLI_MODELS:
        return stripped
    key = stripped.lower().replace("-", "_").replace(" ", "_")
    return _MODEL_TO_CLI.get(key, stripped)


# 只读的 gflow 调用（读余额）用无窗口浏览器：gflow 读不到时会打开 Flow 页面去读，默认是有窗口的，会在你屏幕上一闪
HEADLESS_ENV = {"GFLOW_CLI_BROWSER_VISIBILITY": "headless"}


async def _run_gflow(*args: str, timeout: float = _SUBPROCESS_TIMEOUT_S,
                     extra_env: dict[str, str] | None = None) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, **(extra_env or {})},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", f"{' '.join(args[:3])} 超时"
    code = proc.returncode if proc.returncode is not None else -1
    return code, out.decode(errors="replace"), err.decode(errors="replace")


def _build_video_cmd(args: dict[str, Any]) -> tuple[list[str] | None, str | None]:
    """把 MCP 风格的参数字典映射为零扣点 `gflow video <mode> ... --max-credits 0 --json` 命令。"""
    unknown = sorted(k for k in args if k not in _KNOWN_VIDEO_ARGS)
    if unknown:
        log.warning("quote.unknown_args", keys=unknown)

    raw_mode = args.get("mode")
    mode = "t2v" if raw_mode is None or str(raw_mode).strip() == "" else str(raw_mode).strip().lower()
    if mode == "extend":
        return _build_extend_cmd(args)
    if mode not in _VALID_VIDEO_MODES:
        return None, f"不支持的视频模式：{mode}"

    raw_prompt = args.get("prompt")
    prompt = str(raw_prompt) if isinstance(raw_prompt, str) and raw_prompt.strip() else _DEFAULT_QUOTE_PROMPT

    cmd: list[str] = [gflow_bin(), "video", mode]
    prompt_starts_with_dash = prompt.startswith("-")
    if not prompt_starts_with_dash:
        cmd.append(prompt)

    model = args.get("model")
    if isinstance(model, str) and model.strip():
        cmd.extend(["--model", _normalize_model(model)])

    duration = args.get("duration")
    if duration is not None and not isinstance(duration, bool):
        dur_str = str(duration).strip()
        if dur_str:
            cmd.extend(["--duration", dur_str])

    resolution = args.get("resolution")
    if isinstance(resolution, str) and resolution.strip():
        cmd.extend(["--resolution", resolution.strip()])

    aspect = args.get("aspect")
    if isinstance(aspect, str) and aspect.strip():
        cmd.extend(["--aspect", aspect.strip()])

    count = args.get("count")
    if count is not None and not isinstance(count, bool):
        count_str = str(count).strip()
        if count_str:
            cmd.extend(["--count", count_str])

    initial_frame = args.get("initial_frame")
    if isinstance(initial_frame, str) and initial_frame.strip():
        cmd.extend(["--initial-frame", initial_frame.strip()])

    end_frame = args.get("end_frame")
    if isinstance(end_frame, str) and end_frame.strip():
        cmd.extend(["--end-frame", end_frame.strip()])

    refs = args.get("reference_images")
    if isinstance(refs, (list, tuple)):
        for ref in refs:
            if isinstance(ref, str) and ref.strip():
                cmd.extend(["--ref", ref.strip()])
    elif refs is not None:
        log.warning("quote.invalid_reference_images", value_type=type(refs).__name__)

    # 强制零扣点：无论 args 里传入什么，这里永远固定为 0
    cmd.extend(["--max-credits", "0", "--json"])
    if prompt_starts_with_dash:
        cmd.extend(["--", prompt])

    return cmd, None


def _build_extend_cmd(args: dict[str, Any]) -> tuple[list[str] | None, str | None]:
    """`gflow video extend <SOURCE> <PROMPT> [--duration N] [--aspect] [--ref …] --max-credits 0 --json`。"""
    source = args.get("source")
    if not isinstance(source, str) or not source.strip():
        return None, "延长要指定被延长的视频"
    raw_prompt = args.get("prompt")
    prompt = str(raw_prompt) if isinstance(raw_prompt, str) and raw_prompt.strip() else _DEFAULT_QUOTE_PROMPT
    cmd: list[str] = [gflow_bin(), "video", "extend", "--", source.strip(), prompt] if prompt.startswith("-") or source.startswith("-") else [gflow_bin(), "video", "extend", source.strip(), prompt]
    opts: list[str] = []
    duration = args.get("duration")
    if duration is not None and not isinstance(duration, bool) and str(duration).strip():
        opts.extend(["--duration", str(duration).strip()])
    aspect = args.get("aspect")
    if isinstance(aspect, str) and aspect.strip():
        opts.extend(["--aspect", aspect.strip()])
    refs = args.get("reference_images")
    if isinstance(refs, (list, tuple)):
        for ref in refs:
            if isinstance(ref, str) and ref.strip():
                opts.extend(["--ref", ref.strip()])
    # 强制零扣点。--yes 只跳过交互确认（否则无人输入会直接中止，读不到报价）；
    # 新版 Flow 上 extend 在设了 --max-credits 时于提交前读报价，超过 0 即拒绝（上游 cli 说明）
    opts.extend(["--yes", "--max-credits", "0", "--json"])
    if "--" in cmd:   # 选项放在 -- 之前
        i = cmd.index("--")
        cmd = cmd[:i] + opts + cmd[i:]
    else:
        cmd = cmd + opts
    return cmd, None


def _extract_error_fields(
    data: dict[str, Any] | None,
    err_obj: dict[str, Any] | None,
    stderr: str,
    code: int,
) -> tuple[str, str]:
    err_type = "gflow-error"
    err_detail = ""
    if err_obj is not None:
        err_type = str(err_obj.get("type") or err_obj.get("class") or err_obj.get("title") or err_type)
        raw_detail = err_obj.get("detail") or err_obj.get("message") or err_obj.get("title")
        if raw_detail is not None:
            err_detail = str(raw_detail).strip()[:200]
    elif data is not None:
        raw_err = data.get("error")
        if isinstance(raw_err, str) and raw_err.strip():
            err_detail = raw_err.strip()[:200]
    if not err_detail:
        err_detail = stderr.strip()[:200] or f"gflow 退出码 {code}"
    return err_type, err_detail


@dataclass(frozen=True)
class _CacheEntry:
    credits: int
    at: str
    ts: float


class Quoter:
    """零扣点视频核价 + 余额读取，带 TTL 内存缓存。"""

    def __init__(
        self,
        run: RunFn = _run_gflow,
        ttl_s: float = QUOTE_TTL_S,
        clock: Callable[[], float] = time.time,
        *,
        balance_ttl_s: float = BALANCE_TTL_S,
        balance_run: RunFn | None = None,
    ) -> None:
        self._run = run
        # 读余额：默认用无窗口浏览器；测试注入了 run 时沿用它
        self._balance_run = balance_run or (functools.partial(_run_gflow, extra_env=HEADLESS_ENV) if run is _run_gflow else run)
        self._balance_inflight: asyncio.Future[dict[str, Any]] | None = None
        self.ttl_s = ttl_s
        self.balance_ttl_s = balance_ttl_s
        self._clock = clock
        self._quote_cache: dict[tuple[str, ...], _CacheEntry] = {}
        self._balance_cache: _CacheEntry | None = None

    async def quote(self, kind: Literal["video", "image"], args: dict[str, Any]) -> dict[str, Any]:
        if kind == "image":
            return {"credits": 0, "source": "free"}
        if kind != "video":
            return {
                "credits": None,
                "source": "error",
                "error": {"type": "bad-parameter", "detail": f"不支持的核价类型：{kind}"},
            }

        cmd, err_msg = _build_video_cmd(args or {})
        if cmd is None:
            return {
                "credits": None,
                "source": "error",
                "error": {"type": "bad-parameter", "detail": err_msg or "核价参数无效"},
            }

        # 二次防线：执行前校验 --max-credits 永远唯一且为 0
        cap_idx = cmd.index("--max-credits")
        if cmd.count("--max-credits") != 1 or cmd[cap_idx + 1] != "0" or "--no-max-credits" in cmd:
            log.error("quote.unsafe_command_blocked", cmd=cmd)
            return {
                "credits": None,
                "source": "error",
                "error": {"type": "unsafe-quote-command", "detail": "核价命令未满足零扣点约束，已拦截"},
            }

        cache_key = tuple(cmd[1:])
        now = self._clock()
        cached = self._quote_cache.get(cache_key)
        if cached is not None and (now - cached.ts) < self.ttl_s:
            return {"credits": cached.credits, "source": "cache", "at": cached.at}

        try:
            code, stdout, stderr = await self._run(*cmd)
        except Exception as exc:  # noqa: BLE001
            log.error("quote.subprocess_exception", error=str(exc))
            return {
                "credits": None,
                "source": "error",
                "error": {"type": "subprocess-error", "detail": str(exc)[:200]},
            }

        data = _parse_json_dict(stdout)
        err_obj = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), dict) else None
        charged: Any = None
        if err_obj is not None and "charged" in err_obj:
            charged = err_obj["charged"]
        elif isinstance(data, dict) and "charged" in data:
            charged = data["charged"]

        err_type, err_detail = _extract_error_fields(data, err_obj, stderr, code)

        if code == 0:
            log.error("quote.unexpected_submit", exit_code=code, charged=charged, mode=cmd[2])
            return {
                "credits": None,
                "source": "error",
                "charged": charged,
                "error": {
                    "type": "unexpected-submit",
                    "detail": "核价命令退出码为 0，可能已实际提交，请核查 Flow 账号记录",
                },
            }

        if charged is not None and charged != "no":
            log.error("quote.unexpected_charge", exit_code=code, charged=charged, error_type=err_type)
            return {
                "credits": None,
                "source": "error",
                "charged": charged,
                "error": {"type": err_type, "detail": err_detail},
            }

        if code != _CREDIT_CAP_EXIT_CODE:
            return {
                "credits": None,
                "source": "error",
                "error": {"type": err_type, "detail": err_detail},
            }

        if err_obj is None:
            return {
                "credits": None,
                "source": "error",
                "error": {"type": "invalid-json", "detail": err_detail},
            }

        if charged != "no":
            log.error("quote.missing_charged_no", exit_code=code, charged=charged, error_type=err_type)
            return {
                "credits": None,
                "source": "error",
                "charged": charged,
                "error": {"type": err_type, "detail": err_detail},
            }

        quoted = err_obj.get("quoted")
        if not _is_strict_int(quoted) or quoted < 0:
            return {
                "credits": None,
                "source": "error",
                "error": {"type": err_type, "detail": err_detail},
            }

        done_ts = self._clock()
        at = _iso_from_ts(done_ts)
        self._quote_cache[cache_key] = _CacheEntry(credits=quoted, at=at, ts=done_ts)
        return {"credits": quoted, "source": "flow", "at": at}

    async def balance(self, *, refresh: bool = False) -> dict[str, Any]:
        now = self._clock()
        if not refresh and self._balance_cache is not None and (now - self._balance_cache.ts) < self.balance_ttl_s:
            return {
                "credits": self._balance_cache.credits,
                "at": self._balance_cache.at,
                "source": "cache",
            }
        # 同一时间只读一次：几个页面同时来要余额时共用这一次（否则 gflow 档案被占用，报 ProfileLockedError）
        if self._balance_inflight is None or self._balance_inflight.done():
            self._balance_inflight = asyncio.ensure_future(self._read_balance())
        return await asyncio.shield(self._balance_inflight)

    async def _read_balance(self) -> dict[str, Any]:
        cmd = [gflow_bin(), "credits", "user", "--json"]
        try:
            code, stdout, stderr = await self._balance_run(*cmd)
        except Exception as exc:  # noqa: BLE001
            log.error("credits.subprocess_exception", error=str(exc))
            return {
                "credits": None,
                "at": _iso_from_ts(self._clock()),
                "source": "error",
                "error": {"type": "subprocess-error", "detail": str(exc)[:200]},
            }

        done_ts = self._clock()
        at = _iso_from_ts(done_ts)
        data = _parse_json_dict(stdout)
        if (
            code == 0
            and data is not None
            and data.get("status") == "ok"
            and _is_strict_int(data.get("credits"))
        ):
            credits_val = int(data["credits"])
            self._balance_cache = _CacheEntry(credits=credits_val, at=at, ts=done_ts)
            return {"credits": credits_val, "at": at, "source": "flow"}

        err_obj = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), dict) else None
        err_type, err_detail = _extract_error_fields(data, err_obj, stderr, code)
        return {
            "credits": None,
            "at": at,
            "source": "error",
            "error": {"type": err_type, "detail": err_detail},
        }

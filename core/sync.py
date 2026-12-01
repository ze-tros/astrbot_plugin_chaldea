"""Sync one bound account: log in, store the ``toplogin`` snapshot, pull the in-game summon history.

Only read-only game requests are made. The history is fetched banner by banner
(``gachadrawhistory``) and only for banners whose game-side counter changed since the last
sync, so a re-sync after a few pulls is a handful of requests.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .account import collection_totals, parse_toplogin, summarize_counts, table_sizes
from .fgo_cn import FgoClient, FgoError, server_label
from .gacha import parse_import_payload
from .gamedata import BANNER_SOURCE_ATLAS, GameData

MAX_HISTORY_BANNERS = 300
"""Banners fetched in one sync; the rest is left for the next run so nothing runs unbounded."""
CHECKPOINT_EVERY = 40
PROGRESS_EVERY = 50
MAX_CONSECUTIVE_FAILURES = 5
NEW_ACCOUNT_WINDOW = 15 * 60
SYNC_ORDER_VERSION = 2
"""Layout version of the stored card positions; ``0`` (or absent) means positions were not kept."""


@dataclass
class HistoryPlan:
    fetch: list[tuple[int, int]]
    """``(gacha_id, game counter)`` pairs to fetch, newest banner first."""

    deferred: int = 0
    skipped: int = 0


@dataclass
class SyncResult:
    server: str = ""
    master_name: str = ""
    master_lv: int = 0
    friend_code: str = ""
    captured_at: int = 0
    servants: int = 0
    equips: int = 0
    stone: int = 0
    tickets: int = 0
    banners_total: int = 0
    history_banners: int = 0
    history_pulls: int = 0
    counted_pulls: int = 0
    deferred: int = 0
    skipped: int = 0
    failed: int = 0
    records_added: int = 0
    records_total: int = 0
    reordered: int = 0
    """Banners fetched again only to write the real card order onto stored pulls."""
    total_pulls: int = 0
    """Pulls on record for the whole account history, friend-point summons excluded."""
    total_banners: int = 0
    five_owned: int = 0
    five_total: int | None = None
    """★5 servant copies ever obtained according to the 图鉴; ``None`` when it has no total."""
    tables: dict[str, int] = field(default_factory=dict)
    """Row count per table in the login response (diagnostics, no contents)."""
    new_account: bool = False
    error: str = ""
    stage: str = ""

    @property
    def logged_in(self) -> bool:
        return bool(self.captured_at)


def plan_history(
    gacha_counts: list[dict[str, Any]] | None,
    synced: dict[str, Any] | None,
    game_data: GameData,
) -> HistoryPlan:
    """Decide which banners need a history fetch.

    Friend-point banners and ids the game data does not know are skipped: their rows could not
    be told apart from ordinary summons. Banners whose counter is unchanged since ``synced``
    are skipped too, and so are the banners of the supplement: they closed years before the
    game's history begins, so there is nothing left to fetch.
    """
    done = {str(key): int(value or 0) for key, value in (synced or {}).items()}
    todo: list[tuple[int, int]] = []
    skipped = 0
    entries: list[tuple[int, int, int]] = []  # (created_at, gacha_id, counter)
    for row in gacha_counts or []:
        if not isinstance(row, dict):
            continue
        try:
            gacha_id = int(row.get("gacha_id") or 0)
        except (TypeError, ValueError):
            continue
        if gacha_id <= 0:
            continue
        # a bad counter or date never drops the banner: it is only sorted first and re-fetched next time
        entries.append((_int_or(row.get("created_at")), gacha_id, _int_or(row.get("num"))))
    for created_at, gacha_id, num in sorted(entries, key=lambda entry: (-entry[0], -entry[1])):
        banner = game_data.banner_by_id(gacha_id)
        if banner is None or banner.gacha_type == "friendPoint":
            skipped += 1
            continue
        if banner.source != BANNER_SOURCE_ATLAS:
            continue
        if done.get(str(gacha_id)) == num:
            continue
        todo.append((gacha_id, num))
    return HistoryPlan(todo[:MAX_HISTORY_BANNERS], max(0, len(todo) - MAX_HISTORY_BANNERS), skipped)


def _int_or(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def history_payload(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrap ``gachadrawhistory`` rows the way the importer expects a game response."""
    return {"cache": {"replaced": {"userGachaDrawHistory": rows}}}


def is_fresh_account(snapshot: dict[str, Any], now: int) -> bool:
    """True when the character was created moments ago, i.e. the login probably hit the wrong server."""
    master = snapshot.get("master") or {}
    created = int(master.get("created_at") or 0)
    return created > 0 and now - created <= NEW_ACCOUNT_WINDOW and int(master.get("lv") or 0) <= 1


async def sync_account(
    client: FgoClient,
    credential: dict[str, Any],
    game_data: GameData,
    *,
    put_snapshot: Callable[[dict[str, Any]], Awaitable[None]],
    gacha_store: Any,
    owner: str,
    account_key: str,
    on_progress: Callable[[int, int], Awaitable[None]] | None = None,
) -> SyncResult:
    """Log in with ``credential`` and bring the local snapshot and summon history up to date."""
    server = str(credential.get("server") or "")
    result = SyncResult(server=server)
    try:
        session, root = await client.login(credential, server)
    except FgoError as exc:
        result.error, result.stage = str(exc), exc.stage
        return result

    now = int(time.time())
    snapshot = parse_toplogin(root, game_data, now=now)
    if snapshot is None:
        result.error, result.stage = "游戏服务器没有返回账号数据（toplogin 缺少 userGame）", "toplogin"
        return result
    await put_snapshot(snapshot)
    master = snapshot["master"]
    result.master_name = str(master.get("name") or "")
    result.master_lv = int(master.get("lv") or 0)
    result.friend_code = str(master.get("friend_code") or "")
    result.captured_at = int(snapshot.get("captured_at") or 0)
    result.servants = len(snapshot.get("servants") or [])
    result.equips = len(snapshot.get("equips") or [])
    result.stone = int(master.get("stone") or 0)
    result.tickets = int(snapshot.get("tickets") or 0)
    result.new_account = is_fresh_account(snapshot, now)
    result.tables = table_sizes(root)
    counts = summarize_counts(snapshot)
    result.total_pulls = counts["gacha_pulls"]
    result.total_banners = counts["gacha_banners"]
    result.five_owned, _five_kinds, result.five_total = collection_totals(snapshot, game_data)

    stored = await gacha_store.get(owner, account_key)
    sync_state = stored.get("sync") or {}
    synced = {
        str(key): int(value or 0)
        for key, value in (sync_state.get("banners") or {}).items()
    }
    if int(sync_state.get("order") or 0) != SYNC_ORDER_VERSION:
        # These records were stored before card positions were kept, so the order inside
        # each summon is unknown. Fetching their banners once more lets the merge write the
        # game's order onto the stored pulls (nothing is added twice).
        with_records = {str(record.get("banner_id") or 0) for record in stored.get("records") or []}
        result.reordered = sum(1 for key in with_records if synced.pop(key, None) is not None)
    plan = plan_history(snapshot.get("gacha_counts"), synced, game_data)
    result.banners_total = len(snapshot.get("gacha_counts") or [])
    result.deferred = plan.deferred
    result.skipped = plan.skipped

    pending: list[dict[str, Any]] = []
    done: dict[str, int] = {}

    async def flush() -> None:
        nonlocal pending, done
        if pending:
            added, total = await gacha_store.merge(owner, account_key, pending)
            result.records_added += added
            result.records_total = total
        if done:
            synced.update(done)
            await gacha_store.set_sync(owner, account_key, synced, order=SYNC_ORDER_VERSION)
        pending, done = [], {}

    failures_in_a_row = 0
    for index, (gacha_id, num) in enumerate(plan.fetch, 1):
        try:
            rows = await client.draw_history(session, gacha_id)
        except FgoError as exc:
            if not exc.transient:
                result.error, result.stage = str(exc), exc.stage
                break
            result.failed += 1
            failures_in_a_row += 1
            if failures_in_a_row >= MAX_CONSECUTIVE_FAILURES:
                result.error, result.stage = "连续多次拉取召唤履历失败，已暂停同步", "gachadrawhistory"
                break
            continue
        failures_in_a_row = 0
        parsed = parse_import_payload(history_payload(rows), game_data, now=now, source="server")
        pending.extend(parsed.records)
        done[str(gacha_id)] = num
        result.history_banners += 1
        result.history_pulls += len(parsed.records)
        result.counted_pulls += num
        if index % CHECKPOINT_EVERY == 0:
            await flush()
        if on_progress is not None and index % PROGRESS_EVERY == 0 and index < len(plan.fetch):
            await on_progress(index, len(plan.fetch))
    await flush()
    return result


def sync_summary_text(result: SyncResult, *, account_name: str = "") -> str:
    """Human-readable outcome of :func:`sync_account` (also used when it stopped halfway)."""
    lines: list[str] = []
    if result.logged_in:
        who = result.master_name or "未知御主"
        name = f"{account_name} · " if account_name else ""
        lines.append(f"{name}{who}（Lv.{result.master_lv}）· {server_label(result.server)}")
        lines.append(
            f"从者 {result.servants} 位 · 礼装 {result.equips} 张 · 圣晶石 {result.stone} · 呼符 {result.tickets}"
        )
        if result.new_account:
            lines.append(
                "注意：这个 B 站账号在该服看起来是刚创建的角色。如果你玩的是另一个区服，"
                "请发送 `fgo登录 苹果` 或 `fgo登录 安卓` 重新扫码。"
            )
        if result.total_banners:
            history_line = f"历年召唤 {result.total_pulls} 抽（{result.total_banners} 个卡池，不含友情点）"
            if result.five_owned or result.five_total is not None:
                history_line += f" · 五星从者持有 {result.five_owned} 张"
                if result.five_total is not None:
                    history_line += f" / 累计获得 {result.five_total} 张"
            lines.append(history_line)
        if result.history_banners:
            lines.append(
                f"召唤履历：已同步 {result.history_banners} 个卡池，新增 {result.records_added} 条记录"
                f"（当前共 {result.records_total} 条）"
            )
            if result.history_pulls < result.counted_pulls:
                lines.append(
                    f"履历共 {result.history_pulls} 抽，游戏计数为 {result.counted_pulls} 抽；"
                    "差额可能是游戏已不再保留的早期记录。"
                )
        elif not result.error:
            lines.append("召唤履历：没有需要更新的卡池。")
        if result.reordered and not result.failed:
            lines.append("已按召唤履历返回的行序补齐各次召唤内的出卡顺序。")
        if result.deferred:
            lines.append(f"还有 {result.deferred} 个卡池的履历未同步，发送 `fgo同步` 继续。")
        if result.skipped:
            lines.append(f"另有 {result.skipped} 个友情点 / 未知卡池不拉取履历。")
        if result.failed:
            lines.append(f"{result.failed} 个卡池的履历暂时拉取失败，稍后发送 `fgo同步` 重试。")
    if result.error:
        lines.append(f"同步中断：{result.error}" if result.logged_in else f"登录失败：{result.error}")
    return "\n".join(lines)

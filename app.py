"""集合竞价试算网页。

运行方式：
    python app.py
或（Docker Compose 中使用）：
    gunicorn --bind 0.0.0.0:5000 app:app

页面把最近一次成功试算的“昨收价 + 申报清单（含原单号）”作为一份快照
交给浏览器保存在当前标签页的 sessionStorage 中。编辑草稿时，只要草稿
仍能通过原有校验、昨收价相同、有效申报按原顺序逐笔一致，结果就标为
“当前”；否则标为“上次试算”。结果中的单号始终指快照里的那份申报，
不会随草稿行的移动或重新编号而改变。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from flask import Flask, jsonify, render_template, request

from auction import BUY, SELL, Order, run_auction

MAX_ORDERS = 24
MAX_ACCOUNT_LABEL_LEN = 64
MAX_INT_DIGITS = 9
MAX_INT_VALUE = 10**MAX_INT_DIGITS - 1
INT_PATTERN = re.compile(r"^[0-9]+$")
SAMPLE_PATH = Path(__file__).with_name("sample_orders.json")

# 试算快照格式版本；浏览器 sessionStorage 与隐藏字段共用。
TRIAL_STATE_VERSION = 1
TRIAL_STATE_FIELD = "trial_state"

SIDE_ALIASES = {
    "buy": BUY,
    "买": BUY,
    "sell": SELL,
    "卖": SELL,
}


def load_sample() -> dict:
    with SAMPLE_PATH.open(encoding="utf-8") as handle:
        data = json.load(handle)
    return data


def _blank_row() -> dict:
    return {
        "side": "",
        "account_group": "",
        "price": "",
        "lots": "",
        "order_no": "",
        "blank": True,
    }


def _pad_rows(rows: list[dict]) -> list[dict]:
    """表格始终展示 MAX_ORDERS 行，便于继续录入。"""
    padded = list(rows)
    while len(padded) < MAX_ORDERS:
        padded.append(_blank_row())
    return padded


def _sample_rows() -> tuple[str, list[dict]]:
    data = load_sample()
    rows: list[dict] = []
    for index, item in enumerate(data["orders"], start=1):
        rows.append(
            {
                "side": item["side"],
                "account_group": item["account_group"],
                "price": str(item["price"]),
                "lots": str(item["lots"]),
                "order_no": index,
                "blank": False,
            }
        )
    return str(data["prev_close"]), _pad_rows(rows)


def _as_text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _parse_positive_int(raw: str) -> int | None:
    text = raw.strip()
    if not text or not INT_PATTERN.fullmatch(text):
        return None
    if len(text.lstrip("0")) > MAX_INT_DIGITS:
        return None
    value = int(text)
    return value if value > 0 else None


def _is_positive_int_value(value: object) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 1 <= value <= MAX_INT_VALUE
    )


@dataclass
class Draft:
    """一次表单草稿的校验结果。orders 仅在完全通过校验时才有内容。"""

    prev_close_raw: str
    prev_close: int | None
    rows: list[dict]
    orders: list[Order]
    errors: list[str]

    @property
    def valid(self) -> bool:
        return not self.errors


def _parse_draft(
    prev_close_raw: str,
    sides: list[str],
    groups: list[str],
    prices: list[str],
    lots_values: list[str],
) -> Draft:
    """按原有规则解析并校验草稿，行号即表单中的行号。"""
    prev_close_raw = _as_text(prev_close_raw).strip()
    sides = [_as_text(value) for value in sides]
    groups = [_as_text(value) for value in groups]
    prices = [_as_text(value) for value in prices]
    lots_values = [_as_text(value) for value in lots_values]

    row_count = max(len(sides), len(groups), len(prices), len(lots_values))
    rows: list[dict] = []
    candidates: list[dict] = []
    errors: list[str] = []

    for index in range(row_count):
        side = sides[index] if index < len(sides) else ""
        group = groups[index] if index < len(groups) else ""
        price = prices[index] if index < len(prices) else ""
        lots = lots_values[index] if index < len(lots_values) else ""
        blank = not any(value.strip() for value in (side, group, price, lots))
        row = {
            "side": side.strip(),
            "account_group": group.strip(),
            "price": price.strip(),
            "lots": lots.strip(),
            "order_no": "" if blank else len(candidates) + 1,
            "blank": blank,
        }
        rows.append(row)
        if not blank:
            candidates.append({"row": row, "form_row": index + 1})

    if not rows:
        rows = [_blank_row()]

    prev_close = _parse_positive_int(prev_close_raw)
    if prev_close is None:
        errors.append(f"昨收价必须为不超过 {MAX_INT_DIGITS} 位的正整数。")

    if not candidates:
        errors.append("至少填写一笔申报。")
    elif len(candidates) > MAX_ORDERS:
        errors.append(
            f"同一标的至多录入 {MAX_ORDERS} 笔申报，当前提交了 {len(candidates)} 笔。"
        )

    parsed: list[dict] = []
    for item in candidates:
        row = item["row"]
        form_row = item["form_row"]
        side = SIDE_ALIASES.get(row["side"])
        if side is None:
            errors.append(f"第 {form_row} 行：请选择买卖方向。")

        group = row["account_group"]
        if not group:
            errors.append(f"第 {form_row} 行：账户组不能为空。")
        elif len(group) > MAX_ACCOUNT_LABEL_LEN:
            errors.append(
                f"第 {form_row} 行：账户组不能超过 {MAX_ACCOUNT_LABEL_LEN} 个字符。"
            )

        price = _parse_positive_int(row["price"])
        if price is None:
            errors.append(
                f"第 {form_row} 行：报价必须为不超过 {MAX_INT_DIGITS} 位的正整数。"
            )

        lots = _parse_positive_int(row["lots"])
        if lots is None:
            errors.append(
                f"第 {form_row} 行：手数必须为不超过 {MAX_INT_DIGITS} 位的正整数。"
            )

        parsed.append(
            {
                "order_no": row["order_no"],
                "side": side,
                "account_group": group,
                "price": price,
                "lots": lots,
            }
        )

    orders: list[Order] = []
    if not errors:
        orders = [
            Order(
                order_id=item["order_no"],
                side=item["side"],
                account_group=item["account_group"],
                price=item["price"],
                lots=item["lots"],
            )
            for item in parsed
        ]

    return Draft(
        prev_close_raw=prev_close_raw,
        prev_close=prev_close,
        rows=rows,
        orders=orders,
        errors=errors,
    )


def _draft_from_form(form) -> Draft:
    return _parse_draft(
        form.get("prev_close", ""),
        form.getlist("side"),
        form.getlist("account_group"),
        form.getlist("price"),
        form.getlist("lots"),
    )


def _draft_from_payload(payload: object) -> Draft:
    """从 /api 请求里的草稿 JSON 还原成同样的校验结果。"""
    if not isinstance(payload, dict):
        payload = {}
    raw_rows = payload.get("rows")
    if not isinstance(raw_rows, list):
        raw_rows = []

    sides: list[str] = []
    groups: list[str] = []
    prices: list[str] = []
    lots_values: list[str] = []
    for item in raw_rows:
        item = item if isinstance(item, dict) else {}
        sides.append(_as_text(item.get("side")))
        groups.append(_as_text(item.get("account_group")))
        prices.append(_as_text(item.get("price")))
        lots_values.append(_as_text(item.get("lots")))

    return _parse_draft(
        _as_text(payload.get("prev_close")),
        sides,
        groups,
        prices,
        lots_values,
    )


def _state_from_result(result) -> dict:
    """把一次成功试算的昨收与申报按原单号收成快照。"""
    return {
        "version": TRIAL_STATE_VERSION,
        "prev_close": result.prev_close,
        "orders": [
            {
                "order_no": allocation.order.order_id,
                "side": allocation.order.side,
                "account_group": allocation.order.account_group,
                "price": allocation.order.price,
                "lots": allocation.order.lots,
            }
            for allocation in result.allocations
        ],
    }


def _normalize_state(data: object) -> dict:
    """严格校验并规范化快照；任何不合规都视为不可用。"""
    if not isinstance(data, dict):
        raise ValueError("试算记录格式不正确。")
    if data.get("version") != TRIAL_STATE_VERSION:
        raise ValueError("不支持的试算记录版本。")

    prev_close = data.get("prev_close")
    if not _is_positive_int_value(prev_close):
        raise ValueError("试算记录的昨收价无效。")

    raw_orders = data.get("orders")
    if not isinstance(raw_orders, list) or not 1 <= len(raw_orders) <= MAX_ORDERS:
        raise ValueError("试算记录的申报数量无效。")

    orders: list[dict] = []
    for index, item in enumerate(raw_orders, start=1):
        if not isinstance(item, dict):
            raise ValueError("试算记录的申报格式不正确。")
        side = item.get("side")
        if side not in (BUY, SELL):
            raise ValueError("试算记录的买卖方向无效。")
        group = item.get("account_group")
        if not isinstance(group, str):
            raise ValueError("试算记录的账户组无效。")
        group = group.strip()
        if not group or len(group) > MAX_ACCOUNT_LABEL_LEN:
            raise ValueError("试算记录的账户组无效。")
        price = item.get("price")
        lots = item.get("lots")
        if not _is_positive_int_value(price) or not _is_positive_int_value(lots):
            raise ValueError("试算记录的报价或手数无效。")
        orders.append(
            {
                "order_no": index,
                "side": side,
                "account_group": group,
                "price": price,
                "lots": lots,
            }
        )

    return {
        "version": TRIAL_STATE_VERSION,
        "prev_close": prev_close,
        "orders": orders,
    }


def _parse_state(raw: object) -> dict | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        data = json.loads(raw)
        return _normalize_state(data)
    except (TypeError, ValueError):
        return None


def _orders_from_state(state: dict) -> tuple[int, list[Order]]:
    normalized = _normalize_state(state)
    orders = [
        Order(
            order_id=item["order_no"],
            side=item["side"],
            account_group=item["account_group"],
            price=item["price"],
            lots=item["lots"],
        )
        for item in normalized["orders"]
    ]
    return normalized["prev_close"], orders


def _draft_matches_state(draft: Draft, state: dict) -> bool:
    """草稿校验通过、昨收相同、有效申报按原顺序逐笔一致才算一致。

    这里刻意比较“顺序”而不是报价的集合：同价的不同申报互换位置会改变
    逐单优先级，必须提示重新试算。
    """
    if not draft.valid or draft.prev_close is None:
        return False
    state_prev_close, state_orders = _orders_from_state(state)
    if draft.prev_close != state_prev_close:
        return False
    if len(draft.orders) != len(state_orders):
        return False
    return all(
        (
            order.side,
            order.account_group,
            order.price,
            order.lots,
        )
        == (
            reference.side,
            reference.account_group,
            reference.price,
            reference.lots,
        )
        for order, reference in zip(draft.orders, state_orders)
    )


def _render_result(result, status: str) -> str:
    order_by_id = {
        allocation.order.order_id: allocation.order
        for allocation in result.allocations
    }
    return render_template(
        "_result.html",
        result=result,
        order_by_id=order_by_id,
        result_status=status,
    )


def _render_page(
    *,
    prev_close: str,
    rows: list[dict],
    result,
    errors: list[str],
    order_by_id: dict[int, Order],
    trial_state: dict | None,
    result_status: str | None,
    status_code: int,
):
    trial_state_json = (
        json.dumps(trial_state, ensure_ascii=False, separators=(",", ":"))
        if trial_state is not None
        else ""
    )
    return (
        render_template(
            "index.html",
            prev_close=prev_close,
            rows=_pad_rows(rows),
            result=result,
            errors=errors,
            order_by_id=order_by_id,
            max_orders=MAX_ORDERS,
            trial_state=trial_state,
            trial_state_json=trial_state_json,
            result_status=result_status,
        ),
        status_code,
    )


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    if test_config:
        app.config.update(test_config)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.route("/", methods=["GET", "POST"])
    def index():
        result = None
        errors: list[str] = []
        order_by_id: dict[int, Order] = {}
        trial_state: dict | None = None
        result_status: str | None = None

        if request.method == "GET":
            if request.args.get("sample") == "1":
                prev_close_raw, rows = _sample_rows()
            else:
                prev_close_raw, rows = "", _pad_rows([_blank_row()])
        else:
            draft = _draft_from_form(request.form)
            prev_close_raw, rows = draft.prev_close_raw, draft.rows
            errors = draft.errors

            if not errors:
                try:
                    result = run_auction(draft.prev_close, draft.orders)
                except ValueError as exc:
                    errors.append(f"试算失败：{exc}")
                else:
                    trial_state = _state_from_result(result)
                    result_status = "current"
                    order_by_id = {
                        order.order_id: order for order in draft.orders
                    }

            if result is None:
                # 退回时仍展示该标签页上一次成功试算；快照由隐藏字段带回。
                previous_state = _parse_state(
                    request.form.get(TRIAL_STATE_FIELD, "")
                )
                if previous_state is not None:
                    try:
                        previous_close, previous_orders = _orders_from_state(
                            previous_state
                        )
                        previous_result = run_auction(
                            previous_close, previous_orders
                        )
                    except (ValueError, RuntimeError):
                        previous_state = None
                    else:
                        result = previous_result
                        trial_state = previous_state
                        order_by_id = {
                            order.order_id: order
                            for order in previous_orders
                        }
                        result_status = (
                            "current"
                            if _draft_matches_state(draft, previous_state)
                            else "stale"
                        )

        status_code = 400 if errors else 200
        return _render_page(
            prev_close=prev_close_raw,
            rows=rows,
            result=result,
            errors=errors,
            order_by_id=order_by_id,
            trial_state=trial_state,
            result_status=result_status,
            status_code=status_code,
        )

    @app.post("/api/compare")
    def compare():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "请求格式不正确。"}), 400
        try:
            state = _normalize_state(payload.get("state"))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        draft = _draft_from_payload(payload.get("draft"))
        status = "current" if _draft_matches_state(draft, state) else "stale"
        return jsonify({"status": status})

    @app.post("/api/restore")
    def restore():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "请求格式不正确。"}), 400
        try:
            state = _normalize_state(payload.get("state"))
            prev_close, orders = _orders_from_state(state)
            result = run_auction(prev_close, orders)
        except (ValueError, RuntimeError) as exc:
            return jsonify({"error": str(exc)}), 400

        draft = _draft_from_payload(payload.get("draft"))
        status = "current" if _draft_matches_state(draft, state) else "stale"
        return jsonify(
            {"status": status, "html": _render_result(result, status)}
        )

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)

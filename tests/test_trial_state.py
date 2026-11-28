import html
import json
import re
from pathlib import Path

import pytest

from app import MAX_ORDERS, create_app


@pytest.fixture()
def client():
    app = create_app({"TESTING": True})
    return app.test_client()


def sample_form() -> dict:
    sample = json.loads(
        Path(__file__).resolve().parents[1]
        .joinpath("sample_orders.json")
        .read_text(encoding="utf-8")
    )
    form = {
        "prev_close": str(sample["prev_close"]),
        "side": [],
        "account_group": [],
        "price": [],
        "lots": [],
    }
    for item in sample["orders"]:
        form["side"].append(item["side"])
        form["account_group"].append(item["account_group"])
        form["price"].append(str(item["price"]))
        form["lots"].append(str(item["lots"]))
    return form


def form_with_orders(prev_close: str, orders: list[dict]) -> dict:
    return {
        "prev_close": prev_close,
        "side": [o["side"] for o in orders],
        "account_group": [o["account_group"] for o in orders],
        "price": [str(o["price"]) for o in orders],
        "lots": [str(o["lots"]) for o in orders],
    }


def extract_trial_state(text: str) -> dict:
    match = re.search(r'id="trial_state" value="([^"]*)"', text)
    assert match, "页面应包含试算快照"
    return json.loads(html.unescape(match.group(1)))


def draft_from_state(state: dict) -> dict:
    return {
        "prev_close": str(state["prev_close"]),
        "rows": [
            {
                "side": o["side"],
                "account_group": o["account_group"],
                "price": str(o["price"]),
                "lots": str(o["lots"]),
            }
            for o in state["orders"]
        ],
    }


def test_home_page_renders(client):
    response = client.get("/")
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    assert "集合竞价试算" in text
    assert "昨收价" in text


def test_sample_renders_and_calculates(client):
    response = client.post("/", data=sample_form())
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    assert "开盘价" in text
    assert "无开盘成交" not in text
    assert "配对成交" in text
    assert "各单余量" in text
    assert "本次试算的申报（按原单号）" in text


def test_validation_rejects_bad_numbers(client):
    response = client.post(
        "/",
        data={
            "prev_close": "10",
            "side": ["buy", "sell"],
            "account_group": ["A", "B"],
            "price": ["0", "10"],
            "lots": ["abc", "2"],
        },
    )
    assert response.status_code == 400
    text = response.get_data(as_text=True)
    assert "报价必须为" in text
    assert "手数必须为" in text


def test_validation_rejects_more_than_24_orders(client):
    form = {
        "prev_close": "10",
        "side": ["buy"] * (MAX_ORDERS + 1),
        "account_group": [f"G{i}" for i in range(MAX_ORDERS + 1)],
        "price": ["10"] * (MAX_ORDERS + 1),
        "lots": ["1"] * (MAX_ORDERS + 1),
    }
    response = client.post("/", data=form)
    assert response.status_code == 400
    assert "至多录入 24 笔" in response.get_data(as_text=True)


def test_no_trade_page(client):
    response = client.post(
        "/",
        data={
            "prev_close": "10",
            "side": ["buy", "sell"],
            "account_group": ["A", "A"],
            "price": ["10", "10"],
            "lots": ["5", "5"],
        },
    )
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    assert "无开盘成交" in text
    assert "余量保持原申报手数" in text


def test_no_trade_still_replaces_successful_trial(client):
    response = client.post(
        "/",
        data={
            "prev_close": "10",
            "side": ["buy", "sell"],
            "account_group": ["A", "A"],
            "price": ["10", "10"],
            "lots": ["5", "5"],
        },
    )
    assert response.status_code == 200
    state = extract_trial_state(response.get_data(as_text=True))
    assert state["prev_close"] == 10
    assert [o["order_no"] for o in state["orders"]] == [1, 2]
    assert 'data-status="current"' in response.get_data(as_text=True)


def test_blank_rows_are_ignored(client):
    response = client.post(
        "/",
        data={
            "prev_close": "10",
            "side": ["buy", "sell", ""],
            "account_group": ["A", "B", ""],
            "price": ["10", "10", ""],
            "lots": ["3", "3", ""],
        },
    )
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    assert "配对成交" in text


def test_validation_rejects_too_many_digits(client):
    response = client.post(
        "/",
        data={
            "prev_close": "10",
            "side": ["buy", "sell"],
            "account_group": ["A", "B"],
            "price": ["1234567890", "10"],
            "lots": ["1", "1"],
        },
    )
    assert response.status_code == 400
    assert "报价必须为" in response.get_data(as_text=True)


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


# --- 单号对照与“当前 / 上次试算” -----------------------------------------


def test_trial_snapshot_numbers_orders_by_effective_entry_order(client):
    # 第 3 行留空，后面的买单依次补上单号。
    orders = [
        {"side": "buy", "account_group": "A", "price": 10, "lots": 3},
        {"side": "sell", "account_group": "B", "price": 10, "lots": 2},
        {"side": "sell", "account_group": "C", "price": 10, "lots": 2},
    ]
    form = form_with_orders("10", orders)
    form["side"].insert(0, "")
    form["account_group"].insert(0, "")
    form["price"].insert(0, "")
    form["lots"].insert(0, "")

    response = client.post("/", data=form)
    assert response.status_code == 200
    state = extract_trial_state(response.get_data(as_text=True))
    assert [(o["order_no"], o["account_group"]) for o in state["orders"]] == [
        (1, "A"),
        (2, "B"),
        (3, "C"),
    ]


def test_compare_accepts_blank_rows_leading_zeros_and_whitespace(client):
    form = sample_form()
    response = client.post("/", data=form)
    state = extract_trial_state(response.get_data(as_text=True))

    draft = {
        "prev_close": " 0010 ",
        "rows": [
            {"side": "", "account_group": "", "price": "", "lots": ""},
            {"side": "buy", "account_group": "A", "price": "011", "lots": "05"},
            {"side": "", "account_group": "", "price": "", "lots": ""},
        ]
        + [
            {
                "side": o["side"],
                "account_group": " " + o["account_group"] + " ",
                "price": "00" + str(o["price"]),
                "lots": str(o["lots"]),
            }
            for o in state["orders"][1:]
        ],
    }
    result = client.post("/api/compare", json={"state": state, "draft": draft})
    assert result.status_code == 200
    assert result.get_json() == {"status": "current"}


def test_compare_marks_changed_account_group_stale(client):
    form = sample_form()
    state = extract_trial_state(
        client.post("/", data=form).get_data(as_text=True)
    )
    draft = draft_from_state(state)
    draft["rows"][0]["account_group"] = "Z"
    result = client.post("/api/compare", json={"state": state, "draft": draft})
    assert result.get_json() == {"status": "stale"}


def test_compare_marks_changed_prev_close_stale(client):
    form = sample_form()
    state = extract_trial_state(
        client.post("/", data=form).get_data(as_text=True)
    )
    draft = draft_from_state(state)
    draft["prev_close"] = "11"
    result = client.post("/api/compare", json={"state": state, "draft": draft})
    assert result.get_json() == {"status": "stale"}


def test_compare_marks_swapped_different_same_price_orders_stale(client):
    # 第 2 行与第 5 行同为 10 元、账户组不同；互换后逐单优先级改变，必须重算。
    form = sample_form()
    state = extract_trial_state(
        client.post("/", data=form).get_data(as_text=True)
    )
    draft = draft_from_state(state)
    draft["rows"][1], draft["rows"][4] = draft["rows"][4], draft["rows"][1]
    result = client.post("/api/compare", json={"state": state, "draft": draft})
    assert result.get_json() == {"status": "stale"}


def test_compare_marks_invalid_draft_stale_but_keeps_state(client):
    form = sample_form()
    state = extract_trial_state(
        client.post("/", data=form).get_data(as_text=True)
    )
    draft = draft_from_state(state)
    draft["rows"][0]["lots"] = "abc"
    result = client.post("/api/compare", json={"state": state, "draft": draft})
    assert result.get_json() == {"status": "stale"}


def test_compare_rejects_tampered_state(client):
    form = sample_form()
    state = extract_trial_state(
        client.post("/", data=form).get_data(as_text=True)
    )
    bad_states = [
        {**state, "prev_close": 0},
        {**state, "version": 99},
        {**state, "orders": []},
        {**state, "orders": [{**state["orders"][0], "side": "hold"}]},
        {**state, "orders": [{**state["orders"][0], "lots": -1}]},
        {
            **state,
            "orders": [
                {**state["orders"][0], "account_group": "A" * 65}
            ],
        },
    ]
    for bad_state in bad_states:
        response = client.post(
            "/api/compare",
            json={"state": bad_state, "draft": draft_from_state(state)},
        )
        assert response.status_code == 400
    response = client.post(
        "/api/compare", json={"state": "not-json", "draft": {"rows": []}}
    )
    assert response.status_code == 400


def test_restore_returns_result_with_original_numbers(client):
    form = sample_form()
    state = extract_trial_state(
        client.post("/", data=form).get_data(as_text=True)
    )
    # 当前草稿已经把后面的买单挪进前面的空行，导致草稿 #1 换人。
    def row_for(order: dict) -> dict:
        return {
            "side": order["side"],
            "account_group": order["account_group"],
            "price": str(order["price"]),
            "lots": str(order["lots"]),
        }

    rows = [{"side": "", "account_group": "", "price": "", "lots": ""}]
    rows.append(row_for(state["orders"][4]))
    rows.extend(row_for(order) for order in state["orders"][:4])
    rows.extend(row_for(order) for order in state["orders"][5:])
    response = client.post(
        "/api/restore",
        json={"state": state, "draft": {"prev_close": "10", "rows": rows}},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["status"] == "stale"
    assert "本次试算的申报（按原单号）" in payload["html"]
    # 草稿 #1 已经换成原 #5（买 C 10 2），但结果里的 #1 仍是原买单（A 11 5）。
    assert re.search(
        r"<td>#1</td>\s*<td>买</td>\s*<td>A</td>\s*<td class=\"num\">11</td>"
        r"\s*<td class=\"num\">5</td>",
        payload["html"],
    )
    # 成交表中买 #1 的报价与账户组仍来自原申报。
    assert re.search(
        r"<td>1</td>\s*<td>#1</td>\s*<td>A</td>\s*<td>11</td>",
        payload["html"],
    )
    # 草稿中的买 C 10 2 出现在结果里时编号为 #5，而不是 #1。
    assert re.search(
        r"<td>#5</td>\s*<td>买</td>\s*<td>C</td>\s*<td class=\"num\">10</td>",
        payload["html"],
    )


def test_restore_marks_unchanged_draft_current(client):
    form = sample_form()
    state = extract_trial_state(
        client.post("/", data=form).get_data(as_text=True)
    )
    draft = draft_from_state(state)
    draft["rows"].insert(0, {"side": "", "account_group": "", "price": "", "lots": ""})
    response = client.post("/api/restore", json={"state": state, "draft": draft})
    assert response.status_code == 200
    assert response.get_json()["status"] == "current"


def test_restore_rejects_bad_state(client):
    response = client.post(
        "/api/restore", json={"state": {"version": 1, "orders": []}}
    )
    assert response.status_code == 400


def test_validation_failure_keeps_draft_and_previous_result(client):
    state = extract_trial_state(
        client.post("/", data=sample_form()).get_data(as_text=True)
    )
    bad_form = form_with_orders(
        "10",
        [{"side": "buy", "account_group": "A", "price": 10, "lots": 3}],
    )
    bad_form["lots"] = ["0"]
    bad_form["trial_state"] = json.dumps(state)

    response = client.post("/", data=bad_form)
    assert response.status_code == 400
    text = response.get_data(as_text=True)
    # 草稿保留（账户组 A、报价 10），并显示校验提示。
    assert 'value="A"' in text
    assert "手数必须为" in text
    # 上一次成功试算仍可查，且明确标为“上次试算”。
    assert "本次试算的申报（按原单号）" in text
    assert 'data-status="stale"' in text
    assert "上次试算" in text
    # 隐藏字段把快照带回，便于继续对照。
    assert extract_trial_state(text)["orders"][0]["account_group"] == "A"


def test_success_replaces_both_result_and_declarations(client):
    first = sample_form()
    first_state = extract_trial_state(
        client.post("/", data=first).get_data(as_text=True)
    )
    assert first_state["prev_close"] == 10

    second_orders = [
        {"side": "buy", "account_group": "X", "price": 12, "lots": 4},
        {"side": "sell", "account_group": "Y", "price": 12, "lots": 4},
    ]
    second = form_with_orders("12", second_orders)
    second["trial_state"] = json.dumps(first_state)
    response = client.post("/", data=second)
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    new_state = extract_trial_state(text)
    assert new_state["prev_close"] == 12
    assert [(o["order_no"], o["account_group"], o["price"]) for o in new_state["orders"]] == [
        (1, "X", 12),
        (2, "Y", 12),
    ]
    assert 'data-status="current"' in text
    assert "#1" in text and "X" in text


def test_draft_with_blank_inserted_still_current(client):
    state = extract_trial_state(
        client.post("/", data=sample_form()).get_data(as_text=True)
    )
    rows = draft_from_state(state)["rows"]
    rows.insert(3, {"side": "", "account_group": "", "price": "", "lots": ""})
    result = client.post(
        "/api/compare",
        json={"state": state, "draft": {"prev_close": "10", "rows": rows}},
    )
    assert result.get_json() == {"status": "current"}

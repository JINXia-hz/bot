"""指令清洗（normalize）的单测。"""

from src.pipeline.normalize import normalize_instruction


def test_action_key_compat():
    instr = normalize_instruction(
        {"action": "record_expense", "params": {"amount": 100, "note": "火锅"}},
        sender="张三",
        text="火锅我付了100",
    )
    assert instr["op"] == "record_expense"


def test_record_expense_defaults():
    instr = normalize_instruction(
        {"op": "record_expense", "params": {"amount": 100, "note": "火锅"}},
        sender="张三",
        text="",
        mentions=["李四"],
    )
    p = instr["params"]
    assert p["user_name"] == "张三"
    assert p["category"] == "其他"
    assert p["people"] == ["张三", "李四"]


def test_record_expense_title_to_note():
    instr = normalize_instruction(
        {"op": "record_expense", "params": {"amount": 50, "title": "火锅"}},
        sender="张三",
    )
    assert instr["params"]["note"] == "火锅"
    assert "title" not in instr["params"]


def test_record_expense_amount_from_text():
    instr = normalize_instruction(
        {"op": "record_expense", "params": {"note": "火锅"}},
        sender="张三",
        text="火锅局我付了150块",
    )
    assert instr["params"]["amount"] == 150.0


def test_record_expense_no_amount_rejected():
    assert (
        normalize_instruction(
            {"op": "record_expense", "params": {}}, sender="张三", text="没有金额"
        )
        is None
    )


def test_repay_defaults():
    instr = normalize_instruction(
        {"op": "repay", "params": {"creditor": "张三", "amount": 50}}, sender="李四"
    )
    assert instr["params"]["debtor"] == "李四"


def test_query_defaults():
    instr = normalize_instruction({"op": "query_owes", "params": {}}, sender="张三")
    assert instr["params"]["person"] == "张三"
    assert instr["params"]["event"] == ""


def test_invalid_instructions():
    assert normalize_instruction("not a dict", sender="a") is None
    assert normalize_instruction({"params": {}}, sender="a") is None
    assert normalize_instruction({"op": "x", "params": None}, sender="a") is None
    assert normalize_instruction({"op": "open_event", "params": {}}, sender="a") is None


def test_open_event_defaults():
    instr = normalize_instruction({"op": "open_event", "params": {"title": "火锅"}}, sender="张三")
    assert instr["params"]["auto_settle_at"] == ""
    assert instr["params"]["auto_settle_hours"] == 24

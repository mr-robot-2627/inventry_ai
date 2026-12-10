"""Comprehensive unit and integration tests for Kirana Uncle AI."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from openpyxl import load_workbook

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.hinglish_guard import (
    contains_devanagari,
    detect_message_language,
    transliterate_devanagari_to_roman,
)
from agent.mcp_client import ADMIN_TOOLS, mcp_tools_to_groq_tools, open_kirana_mcp_session
from agent.orchestrator import KiranaAgent, _enforce_customer_tool_args, _sanitize_tool_result_text
from db.database import db_session
from db.seed_data import seed_database
from mcp_server import tools as db_tools
from tests.fixtures import seed_test_store
from utils.documents import (
    export_khata_balances_csv,
    export_khata_history_csv,
    export_orders_excel,
    generate_invoice_pdf,
    import_products_csv,
)
from utils.khata_parser import parse_khata_command, transcribe_khata_audio
from utils.voice import (
    build_whisper_prompt,
    detect_audio_mime,
    list_active_catalog_names,
    transcribe_voice_audio,
)


class ZeroDemoDataTest(unittest.TestCase):
    def test_clean_seed_has_zero_demo_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "clean.db"
            seed_database(db_path, reset=True)
            with db_session(db_path) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM inventory").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)
                lang_mode = conn.execute(
                    "SELECT value FROM store_settings WHERE key = 'language_mode'"
                ).fetchone()[0]
                self.assertEqual(lang_mode, "auto_per_user")


class KiranaToolsAndDocumentsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_kirana.db"
        self.inv_dir = Path(self._tmp.name) / "invoices"
        seed_test_store(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hinglish_aliases_and_out_of_stock_substitutes(self) -> None:
        res = db_tools.check_inventory(["2 Maggi", "1L doodh", "cheeni"], db_path=self.db_path)
        items = {r["query"]: r["best_match"] for r in res["results"]}
        self.assertIn("Maggi", items["2 Maggi"]["name"])
        self.assertFalse(items["2 Maggi"]["in_stock"])
        self.assertIn("Milk", items["1L doodh"]["name"])
        self.assertTrue(items["1L doodh"]["in_stock"])
        self.assertIn("Sugar", items["cheeni"]["name"])

        subs = db_tools.get_substitutes("Maggi", telegram_id="cust_rahul", db_path=self.db_path)
        self.assertTrue(subs["found_target"])
        sub_names = [s["name"] for s in subs["substitutes"]]
        self.assertTrue(any("YiPPee" in name for name in sub_names))

    def test_customer_history_resolves_vague_biscuit(self) -> None:
        hist = db_tools.get_customer_history("cust_rahul", db_path=self.db_path)
        self.assertTrue(hist["has_history"])
        self.assertTrue(hist["profile_completed"])
        biscuits = [f for f in hist["frequent_items"] if f["category"] == "biscuits"]
        self.assertTrue(biscuits)
        self.assertIn("Good Day", biscuits[0]["name"])

    def test_mandatory_onboarding_gate_and_validation(self) -> None:
        hist = db_tools.get_customer_history("brand_new_user", db_path=self.db_path)
        self.assertFalse(hist["profile_completed"])
        self.assertEqual(hist["missing_profile_fields"], ["name", "phone", "address"])
        self.assertEqual(hist["customer"]["preferred_language"], "english")

        blocked = db_tools.generate_bill(
            "brand_new_user",
            [{"item_query": "doodh", "qty": 1}],
            confirm_order=True,
            db_path=self.db_path,
        )
        self.assertFalse(blocked["success"])
        self.assertEqual(blocked["missing_profile_fields"], ["name", "phone", "address"])

        bad = db_tools.save_customer_profile(
            "brand_new_user",
            name="A",
            phone="12345",
            address="home",
            db_path=self.db_path,
        )
        self.assertFalse(bad["success"])
        self.assertIn("name", bad["validation_errors"])
        self.assertIn("phone", bad["validation_errors"])
        self.assertIn("address", bad["validation_errors"])

        step1 = db_tools.save_customer_profile("brand_new_user", name="Anita Rao", db_path=self.db_path)
        self.assertTrue(step1["success"])
        self.assertFalse(step1["profile_completed"])

        step2 = db_tools.save_customer_profile(
            "brand_new_user",
            phone="9876543211",
            address="Flat 4B, Prestige Oaks, Whitefield Main Rd, Bengaluru 560066",
            db_path=self.db_path,
        )
        self.assertTrue(step2["success"])
        self.assertTrue(step2["profile_completed"])
        self.assertEqual(step2["customer"]["phone"], "+91-9876543211")

    def test_stock_adjust_add_remove_and_ledger(self) -> None:
        add_res = db_tools.adjust_inventory_stock("cheeni", 10, reason="New bag", db_path=self.db_path)
        self.assertTrue(add_res["success"])
        self.assertEqual(add_res["new_stock"], 25)

        rem_res = db_tools.adjust_inventory_stock("cheeni", -5, reason="Damaged", db_path=self.db_path)
        self.assertTrue(rem_res["success"])
        self.assertEqual(rem_res["new_stock"], 20)

        neg_res = db_tools.adjust_inventory_stock("cheeni", -999, reason="Oops", db_path=self.db_path)
        self.assertFalse(neg_res["success"])

        with db_session(self.db_path) as conn:
            moves = conn.execute("SELECT delta, reason FROM stock_movements ORDER BY id ASC").fetchall()
            self.assertEqual([(m["delta"], m["reason"]) for m in moves], [(10, "New bag"), (-5, "Damaged")])

    def test_billing_pdf_invoice_excel_export_status_notifications_and_delete_order(self) -> None:
        with patch.dict(os.environ, {"ADMIN_TELEGRAM_IDS": "999001,999002", "TELEGRAM_BOT_TOKEN": ""}):
            confirmed = db_tools.generate_bill(
                "cust_rahul",
                [{"item_query": "tel", "qty": 2}],
                confirm_order=True,
                db_path=self.db_path,
            )
            self.assertTrue(confirmed["success"])
            self.assertTrue(confirmed["stock_deducted"])
            order_id = confirmed["order_id"]
            self.assertEqual(len(confirmed["admin_notified"]["deliveries"]), 2)
            oil_low = confirmed["low_stock_items"][0]
            self.assertEqual(oil_low["current_stock"], 4)
            self.assertEqual(len(confirmed["reorder_alerts_sent"]), 1)

        # Calling update_inventory_stock again for the same order_id is idempotent
        deduct = db_tools.update_inventory_stock(
            [{"item_query": "tel", "qty": 2}],
            order_id=order_id,
            db_path=self.db_path,
        )
        self.assertTrue(deduct["success"])
        self.assertTrue(deduct.get("already_deducted"))

        # Out for delivery & Delivered send customer messages
        out_res = db_tools.update_order_status(order_id, "out_for_delivery", db_path=self.db_path)
        self.assertTrue(out_res["success"])
        deliv_res = db_tools.update_order_status(order_id, "delivered", db_path=self.db_path)
        self.assertTrue(deliv_res["success"])

        with db_session(self.db_path) as conn:
            cust_msgs = [
                r["message"]
                for r in conn.execute(
                    "SELECT message FROM notifications_log WHERE order_id = ? AND channel = 'telegram' ORDER BY id ASC",
                    (order_id,),
                ).fetchall()
            ]
            self.assertEqual(len(cust_msgs), 2)
            self.assertIn("delivery", cust_msgs[0].lower())
            self.assertIn("deliver", cust_msgs[1].lower())

        # PDF Invoice generation
        pdf_path = generate_invoice_pdf(order_id, db_path=self.db_path, output_dir=self.inv_dir)
        self.assertTrue(pdf_path.exists())
        self.assertTrue(pdf_path.read_bytes().startswith(b"%PDF"))

        # Excel export (.xlsx)
        xlsx_bytes = export_orders_excel(db_path=self.db_path)
        wb = load_workbook(io.BytesIO(xlsx_bytes))
        self.assertEqual(wb.sheetnames, ["Orders Summary", "Order Line Items", "Inventory Snapshot"])
        self.assertGreaterEqual(wb["Orders Summary"].max_row, 3)

        # Delete order and restore stock (4 -> 6)
        del_res = db_tools.delete_order(order_id, restore_stock=True, db_path=self.db_path)
        self.assertTrue(del_res["success"])
        self.assertEqual(len(del_res["restored_items"]), 1)
        oil_after = db_tools.check_inventory(["tel"], db_path=self.db_path)["results"][0]["best_match"]
        self.assertEqual(oil_after["stock_qty"], 6)

    def test_csv_bulk_import(self) -> None:
        csv_data = (
            "sku,name,category,unit,price,gst_rate,stock_qty,reorder_threshold,reorder_qty,aliases\n"
            'SKU-900,Tata Salt 1kg,staples,1kg pack,28,0,25,5,20,"namak, salt"\n'
        ).encode("utf-8")
        res = import_products_csv(csv_data, db_path=self.db_path)
        self.assertEqual(res["added"], 1)
        self.assertEqual(res["errors"], [])
        found = db_tools.check_inventory(["namak"], db_path=self.db_path)["results"][0]["best_match"]
        self.assertEqual(found["name"], "Tata Salt 1kg")

    def test_master_key_unlock_and_readonly_sql_security(self) -> None:
        agent = KiranaAgent(db_path=self.db_path)
        self.assertFalse(agent.is_admin("temp_admin_user"))

        with patch.dict(os.environ, {"ADMIN_MASTER_KEY": "KiranaMaster#2026"}):
            bad = db_tools.unlock_admin_with_master_key("temp_admin_user", "wrong", db_path=self.db_path)
            self.assertFalse(bad["success"])
            self.assertFalse(agent.is_admin("temp_admin_user"))

            good = db_tools.unlock_admin_with_master_key(
                "temp_admin_user", "KiranaMaster#2026", db_path=self.db_path
            )
            self.assertTrue(good["success"])
            self.assertTrue(agent.is_admin("temp_admin_user"))
            self.assertIn("temp_admin_user", db_tools.get_all_admin_recipient_ids(self.db_path))

            db_tools.lock_admin_session("temp_admin_user", db_path=self.db_path)
            self.assertFalse(agent.is_admin("temp_admin_user"))

        # Read-only SQL allows SELECT and blocks DDL/DML/stacked injections
        ok_q = db_tools.run_admin_readonly_query(
            "SELECT order_id, total_amount FROM orders", db_path=self.db_path
        )
        self.assertTrue(ok_q["success"])
        self.assertGreaterEqual(ok_q["row_count"], 1)

        for bad_sql in (
            "DELETE FROM orders",
            "DROP TABLE inventory",
            "SELECT 1; DROP TABLE orders",
            "PRAGMA table_info(orders)",
            "UPDATE customers SET name = 'hacked'",
        ):
            res_bad = db_tools.run_admin_readonly_query(bad_sql, db_path=self.db_path)
            self.assertFalse(res_bad["success"], msg=f"Should have blocked: {bad_sql}")

    def test_same_name_customer_invoice_disambiguation_and_analytics(self) -> None:
        # Create a second customer sharing first name "Rahul" ("Rahul Verma" vs seeded "Rahul Sharma")
        db_tools.save_customer_profile(
            "cust_rahul_2",
            name="Rahul Verma",
            phone="9876599999",
            address="Flat 12, Sapphire Towers, Koramangala 5th Block, Bengaluru 560095",
            db_path=self.db_path,
        )
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": ""}):
            ord2 = db_tools.generate_bill(
                "cust_rahul_2",
                [{"item_query": "doodh", "qty": 1}],
                confirm_order=True,
                db_path=self.db_path,
            )
            self.assertTrue(ord2["success"])

        lookup = db_tools.find_customer_orders_and_invoices("Rahul", db_path=self.db_path)
        self.assertTrue(lookup["success"])
        self.assertTrue(lookup["ambiguous"])
        self.assertEqual(lookup["total_matching_customers"], 2)
        full_names = {c["full_name"] for c in lookup["customers"]}
        self.assertEqual(full_names, {"Rahul Sharma", "Rahul Verma"})

        exact = db_tools.find_customer_orders_and_invoices("Rahul Verma", db_path=self.db_path)
        self.assertFalse(exact["ambiguous"])
        self.assertEqual(exact["customers"][0]["full_name"], "Rahul Verma")

        pdf_res = db_tools.send_invoice_pdf(ord2["order_id"], db_path=self.db_path)
        self.assertTrue(pdf_res["success"])
        self.assertTrue(Path(pdf_res["pdf_path"]).exists())
        Path(pdf_res["pdf_path"]).unlink(missing_ok=True)

        summary = db_tools.get_store_analytics_summary(days=30, db_path=self.db_path)
        self.assertGreater(summary["net_revenue"], 0)
        self.assertGreaterEqual(summary["active_skus"], 1)


class AdaptiveLanguageAndHinglishGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_lang.db"
        seed_test_store(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_per_user_adaptive_language_detection(self) -> None:
        self.assertEqual(db_tools.get_customer_language("u1", db_path=self.db_path), "english")
        self.assertEqual(detect_message_language("Hi, I want to order milk", "english"), "english")
        self.assertEqual(detect_message_language("Bhaiya 2 doodh aur cheeni dena", "english"), "hinglish")
        self.assertEqual(detect_message_language("ok", "hinglish"), "hinglish")
        self.assertEqual(detect_message_language("9876543210", "hinglish"), "hinglish")
        self.assertEqual(detect_message_language("Please reply in English", "hinglish"), "english")

    def test_devanagari_detector_and_transliteration(self) -> None:
        self.assertFalse(contains_devanagari("Ji Bhaiya, 2 Amul doodh ₹148"))
        hindi_text = "जी भैया, 2 पैकेट दूध मिल जाएगा।"
        self.assertTrue(contains_devanagari(hindi_text))
        roman = transliterate_devanagari_to_roman(hindi_text)
        self.assertFalse(contains_devanagari(roman))
        self.assertIn("2", roman)

    def test_orchestrator_persists_history_adapts_language_and_rewrites_devanagari(self) -> None:
        agent = KiranaAgent(db_path=self.db_path)

        class FakeResp:
            def __init__(self, content: str) -> None:
                self.status_code = 200
                self.headers: dict[str, str] = {}
                self._payload = {"choices": [{"message": {"role": "assistant", "content": content}}]}
                self.text = json.dumps(self._payload)

            def json(self) -> dict:
                return self._payload

        responses = [
            FakeResp("जी भैया, अमूल दूध ₹74 में मिल जाएगा।"),
            FakeResp("Ji Bhaiya, Amul doodh ₹74 mein mil jayega!"),
        ]

        async def _fake_post(*args, **kwargs):
            return responses.pop(0)

        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_dummy"}), patch(
            "httpx.AsyncClient.post", new=AsyncMock(side_effect=_fake_post)
        ):
            res = asyncio.run(
                agent.handle_message(telegram_id="user_adapt_1", user_message="Bhaiya 1L doodh chahiye")
            )
            self.assertEqual(res.effective_language, "hinglish")
            self.assertFalse(contains_devanagari(res.reply))
            self.assertEqual(db_tools.get_customer_language("user_adapt_1", db_path=self.db_path), "hinglish")
            self.assertEqual(db_tools.get_customer_language("user_adapt_2", db_path=self.db_path), "english")


class KiranaMCPServerAndFallbackTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_mcp.db"
        seed_test_store(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_real_mcp_stdio_session_and_role_filtering(self) -> None:
        async def _run() -> None:
            async with open_kirana_mcp_session(self.db_path) as session:
                listed = await session.list_tools()
                names = {t.name for t in listed.tools}
                expected = {
                    "get_customer_history",
                    "save_customer_profile",
                    "check_inventory",
                    "admin_check_inventory",
                    "get_substitutes",
                    "update_inventory_stock",
                    "add_inventory_item",
                    "modify_item_price",
                    "delete_inventory_item",
                    "restock_inventory_item",
                    "adjust_inventory_stock",
                    "update_order_status",
                    "delete_order",
                    "list_orders",
                    "set_customer_discount",
                    "find_customer_orders_and_invoices",
                    "send_invoice_pdf",
                    "get_store_analytics_summary",
                    "run_admin_readonly_query",
                    "generate_bill",
                    "send_supplier_reorder_alert",
                    "send_telegram_notification",
                }
                self.assertTrue(expected.issubset(names))

                groq_cust = mcp_tools_to_groq_tools(listed.tools, is_admin=False)
                cust_tools = {t["function"]["name"] for t in groq_cust}
                self.assertTrue(cust_tools.isdisjoint(ADMIN_TOOLS))
                self.assertNotIn("update_inventory_stock", cust_tools)
                self.assertNotIn("send_supplier_reorder_alert", cust_tools)
                bill_schema = next(t for t in groq_cust if t["function"]["name"] == "generate_bill")
                self.assertNotIn("discount_pct", bill_schema["function"]["parameters"].get("properties", {}))

                # Customer MCP tools must never leak stock_qty, available_qty, reorder_threshold, or supplier_name
                for tool_name, args in (
                    ("check_inventory", {"queries": ["doodh", "maggi"]}),
                    ("get_substitutes", {"item_query": "maggi", "telegram_id": "cust_rahul"}),
                    ("get_customer_history", {"telegram_id": "cust_rahul"}),
                    ("generate_bill", {"telegram_id": "cust_rahul", "items": [{"item_query": "doodh", "qty": 99}], "confirm_order": False}),
                ):
                    res = await session.call_tool(tool_name, args)
                    raw_text = res.content[0].text
                    for forbidden in ("stock_qty", "available_qty", "current_stock", "reorder_threshold", "reorder_qty", "supplier_name"):
                        self.assertNotIn(forbidden, raw_text, msg=f"{tool_name} leaked {forbidden}")

                admin_tools = {t["function"]["name"] for t in mcp_tools_to_groq_tools(listed.tools, is_admin=True)}
                self.assertTrue(ADMIN_TOOLS.issubset(admin_tools))

        asyncio.run(_run())

    def test_groq_model_automatic_fallback_on_error(self) -> None:
        agent = KiranaAgent(db_path=self.db_path)

        class FakeResp:
            def __init__(self, status_code: int, payload: dict, text: str = "") -> None:
                self.status_code = status_code
                self.headers: dict[str, str] = {}
                self._payload = payload
                self.text = text or json.dumps(payload)

            def json(self) -> dict:
                return self._payload

        responses = [
            FakeResp(429, {"error": {"message": "rate limit"}}, "rate limit"),
            FakeResp(
                200,
                {"choices": [{"message": {"role": "assistant", "content": "Hello! How can I help?"}}]},
            ),
        ]

        async def _fake_post(*args, **kwargs):
            return responses.pop(0)

        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_dummy"}), patch(
            "httpx.AsyncClient.post", new=AsyncMock(side_effect=_fake_post)
        ):
            data, model_used, fallbacks = asyncio.run(
                agent._call_groq_with_fallback(
                    api_key="gsk_dummy",
                    messages=[{"role": "user", "content": "hi"}],
                    groq_tools=[],
                    model_candidates=[
                        "openai/gpt-oss-20b",
                        "openai/gpt-oss-safeguard-20b",
                        "qwen/qwen3.8-27b",
                    ],
                )
            )
            self.assertEqual(model_used, "openai/gpt-oss-safeguard-20b")
            self.assertEqual(len(fallbacks), 1)
            self.assertEqual(
                db_tools.get_model_settings(self.db_path)["active_model"],
                "openai/gpt-oss-safeguard-20b",
            )

    def test_cross_customer_spoofing_discount_and_sanitizer_guards(self) -> None:
        # Cross-customer telegram_id spoofing is blocked
        ok, err = _enforce_customer_tool_args("get_customer_history", {"telegram_id": "cust_rahul"}, "attacker_1")
        self.assertFalse(ok)
        self.assertIn("Unauthorized", err or "")

        # Same-user args allowed & discount_pct stripped
        bill_args = {"telegram_id": "attacker_1", "items": [{"item_query": "doodh", "qty": 1}], "discount_pct": 50}
        ok2, _ = _enforce_customer_tool_args("generate_bill", bill_args, "attacker_1")
        self.assertTrue(ok2)
        self.assertNotIn("discount_pct", bill_args)

        # Output sanitizer strips warehouse/admin keys
        dirty = json.dumps({"stock_qty": 18, "supplier_name": "Acme", "nested": [{"available_qty": 4, "name": "Milk"}]})
        clean = json.loads(_sanitize_tool_result_text(dirty))
        self.assertNotIn("stock_qty", clean)
        self.assertNotIn("supplier_name", clean)
        self.assertNotIn("available_qty", clean["nested"][0])
        self.assertEqual(clean["nested"][0]["name"], "Milk")


class StreamlitMultiPageDashboardAppTest(unittest.TestCase):
    def test_all_pages_render_without_exceptions_empty_and_populated(self) -> None:
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Empty zero-demo-data store
            empty_db = Path(tmp) / "empty.db"
            seed_database(empty_db, reset=True)
            with patch.dict(os.environ, {"KIRANA_DB_PATH": str(empty_db)}):
                at = AppTest.from_file(str(ROOT_DIR / "interfaces" / "dashboard.py"), default_timeout=15)
                at.run()
                self.assertFalse(at.exception, msg=f"Empty inventory page exception: {at.exception}")
                for page_path in (
                    "app_pages/orders_page.py",
                    "app_pages/khata_page.py",
                    "app_pages/customers_alerts_page.py",
                    "app_pages/ai_admin_page.py",
                ):
                    at.switch_page(page_path).run()
                    self.assertFalse(at.exception, msg=f"Empty {page_path} exception: {at.exception}")

            # 2. Populated store
            pop_db = Path(tmp) / "pop.db"
            seed_test_store(pop_db)
            with patch.dict(os.environ, {"KIRANA_DB_PATH": str(pop_db)}):
                at = AppTest.from_file(str(ROOT_DIR / "interfaces" / "dashboard.py"), default_timeout=15)
                at.run()
                self.assertFalse(at.exception, msg=f"Populated inventory page exception: {at.exception}")
                for page_path in (
                    "app_pages/orders_page.py",
                    "app_pages/khata_page.py",
                    "app_pages/customers_alerts_page.py",
                    "app_pages/ai_admin_page.py",
                ):
                    at.switch_page(page_path).run()
                    self.assertFalse(at.exception, msg=f"Populated {page_path} exception: {at.exception}")


class DigitalKhataAndTelegramSafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "khata_test.db"
        seed_test_store(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_khata_command_parser_hinglish_devanagari_and_spoken_numbers(self) -> None:
        c1 = parse_khata_command("Ramesh ji ne 450 ka saman liya, 200 diye, baaki udhaar")
        self.assertEqual(c1.intent, "credit")
        self.assertEqual(c1.customer_name, "Ramesh")
        self.assertEqual(c1.total_amount, 450.0)
        self.assertEqual(c1.paid_amount, 200.0)
        self.assertIsNone(c1.error)

        c2_hinglish = parse_khata_command("Suresh ji ne dhai sau ka saman liya")
        self.assertEqual(c2_hinglish.intent, "credit")
        self.assertEqual(c2_hinglish.customer_name, "Suresh")
        self.assertEqual(c2_hinglish.total_amount, 250.0)
        self.assertEqual(c2_hinglish.paid_amount, 0.0)

        c_dev = parse_khata_command("रमेश ने 500 का सामान लिया, 100 दिए")
        self.assertEqual(c_dev.intent, "credit")
        self.assertEqual(c_dev.total_amount, 500.0)
        self.assertEqual(c_dev.paid_amount, 100.0)

        p1 = parse_khata_command("Ramesh ne dedh hazaar diye")
        self.assertEqual(p1.intent, "payment")
        self.assertEqual(p1.customer_name, "Ramesh")
        self.assertEqual(p1.amount, 1500.0)

        q1 = parse_khata_command("Ramesh ka kitna baaki hai?")
        self.assertEqual(q1.intent, "query")
        self.assertEqual(q1.customer_name, "Ramesh")

        s1 = parse_khata_command("Aaj ki bikri batao")
        self.assertEqual(s1.intent, "summary")

        r1 = parse_khata_command("Ramesh ko yaad dila do")
        self.assertEqual(r1.intent, "remind")
        self.assertEqual(r1.customer_name, "Ramesh")

        self.assertEqual(parse_khata_command("haan sahi hai").intent, "confirm")
        self.assertEqual(parse_khata_command("nahi galat").intent, "cancel")

        bad = parse_khata_command("Ramesh ne 200 ka saman liya, 500 diye")
        self.assertIsNotNone(bad.error)

    def test_khata_ledger_disambiguation_whatsapp_and_csv_exports(self) -> None:
        # Link existing phone automatically from customers table for Rahul Sharma (+919876543210)
        r1 = db_tools.khata_record_transaction(
            customer_name="Rahul Sharma",
            tx_type="credit",
            total_amount=450.0,
            paid_amount=200.0,
            note="Atta & Maggi",
            db_path=self.db_path,
        )
        self.assertTrue(r1["success"])
        self.assertEqual(r1["balance_after"], 250.0)

        # Payment reduces balance cleanly
        p1 = db_tools.khata_record_transaction(
            customer_name="Rahul Sharma",
            tx_type="payment",
            amount=100.0,
            db_path=self.db_path,
        )
        self.assertTrue(p1["success"])
        self.assertEqual(p1["balance_after"], 150.0)

        # WhatsApp reminder includes sanitized +91 phone and exact balance
        rem = db_tools.khata_prepare_whatsapp_reminder("Rahul Sharma", db_path=self.db_path)
        self.assertTrue(rem["success"])
        self.assertFalse(rem["nothing_due"])
        self.assertIn("https://wa.me/919876543210?text=", rem["whatsapp_url"])
        self.assertIn("150.00", rem["reminder_text"])

        # Ambiguous prefix across two accounts prompts disambiguation
        db_tools.khata_record_transaction(
            customer_name="Rahul Verma",
            tx_type="credit",
            total_amount=300.0,
            paid_amount=0.0,
            phone="9988776655",
            db_path=self.db_path,
        )
        ambig = db_tools.khata_record_transaction(
            customer_name="Rahul",
            tx_type="payment",
            amount=50.0,
            db_path=self.db_path,
        )
        self.assertFalse(ambig["success"])
        self.assertTrue(ambig["ambiguous"])
        self.assertEqual(len(ambig["matches"]), 2)

        # Summary & CSV exports contain expected data
        summary = db_tools.khata_today_summary(db_path=self.db_path)
        self.assertTrue(summary["success"])
        self.assertEqual(summary["credit_sales_today"], 750.0)
        self.assertEqual(summary["cash_collected_today"], 300.0)
        self.assertEqual(summary["total_outstanding_due"], 450.0)

        bal_csv = export_khata_balances_csv(self.db_path).decode("utf-8-sig")
        hist_csv = export_khata_history_csv(self.db_path).decode("utf-8-sig")
        self.assertIn("Rahul Verma", bal_csv)
        self.assertIn("300.00", bal_csv)
        self.assertIn("Atta & Maggi", hist_csv)

    def test_khata_mcp_tools_admin_only_isolation(self) -> None:
        khata_tools = {
            "khata_record_transaction",
            "khata_get_balance",
            "khata_today_summary",
            "khata_prepare_whatsapp_reminder",
        }
        self.assertTrue(khata_tools.issubset(ADMIN_TOOLS))

        async def _verify() -> None:
            async with open_kirana_mcp_session() as session:
                tools_resp = await session.list_tools()
                server_names = {t.name for t in tools_resp.tools}
                self.assertTrue(khata_tools.issubset(server_names))
                customer_tools = {
                    t["function"]["name"] for t in mcp_tools_to_groq_tools(tools_resp.tools, is_admin=False)
                }
                self.assertTrue(customer_tools.isdisjoint(khata_tools))
                admin_tools = {
                    t["function"]["name"] for t in mcp_tools_to_groq_tools(tools_resp.tools, is_admin=True)
                }
                self.assertTrue(khata_tools.issubset(admin_tools))

        asyncio.run(_verify())

    def test_telegram_bot_handlers_and_khata_admin_guard(self) -> None:
        from interfaces import telegram_bot

        captured: dict[str, object] = {}

        class _CaptureAppBuilder:
            def token(self, tok: str):
                captured["token"] = tok
                return self

            def build(self):
                class _FakeApp:
                    def __init__(self) -> None:
                        self.handlers: list[object] = []

                    def add_handler(self, h: object) -> None:
                        self.handlers.append(h)

                    def run_polling(self) -> None:
                        captured["polling_started"] = True

                app = _FakeApp()
                captured["app"] = app
                return app

        with (
            patch.object(telegram_bot, "seed_database"),
            patch.object(telegram_bot, "get_telegram_bot_token", return_value="123456:DUMMY_TOKEN"),
            patch.object(telegram_bot, "ApplicationBuilder", return_value=_CaptureAppBuilder()),
        ):
            telegram_bot.main()

        self.assertTrue(captured.get("polling_started"))
        registered = captured["app"].handlers  # type: ignore[union-attr]
        command_names: list[str] = []
        for h in registered:
            cmds = getattr(h, "commands", None)
            if cmds:
                command_names.extend(list(cmds))
        expected_cmds = {
            "start", "myid", "unlock", "lock", "profile", "clear",
            "model", "setmodel", "lang", "orders", "export", "download_orders",
            "invoice", "status", "restock", "khata",
        }
        self.assertEqual(set(command_names), expected_cmds)
        self.assertEqual(len(command_names), len(expected_cmds))

        # Non-admin Telegram user is rejected cleanly on /khata
        replies: list[str] = []

        class _FakeMsg:
            async def reply_text(self, text: str, **kwargs) -> None:
                replies.append(text)

        class _FakeUser:
            id = 999000111

        class _FakeUpdate:
            effective_user = _FakeUser()
            message = _FakeMsg()

        class _FakeCtx:
            args = ["Ramesh", "ne", "100", "diye"]

        with patch.dict(os.environ, {"KIRANA_DB_PATH": str(self.db_path), "ADMIN_TELEGRAM_IDS": "777"}):
            asyncio.run(telegram_bot.khata_cmd(_FakeUpdate(), _FakeCtx()))  # type: ignore[arg-type]

        self.assertTrue(replies)
        self.assertIn("only store admins", replies[0].lower())

    def test_voice_transcription_mime_catalog_prompt_and_whisper_fallback(self) -> None:
        self.assertEqual(detect_audio_mime("voice.ogg"), "audio/ogg")
        self.assertEqual(detect_audio_mime("clip.mp3"), "audio/mpeg")
        self.assertEqual(detect_audio_mime("memo.m4a"), "audio/mp4")
        self.assertEqual(detect_audio_mime("note.mp4"), "audio/mp4")
        self.assertEqual(detect_audio_mime("rec.wav"), "audio/wav")

        names = list_active_catalog_names(db_path=self.db_path)
        self.assertTrue(names)
        prompt = build_whisper_prompt(mode="store", item_names=names)
        self.assertIn(names[0], prompt)
        self.assertNotIn("stock_qty", prompt)

        # Empty/too-short guard
        empty_res = transcribe_voice_audio(b"123", filename="short.ogg")
        self.assertFalse(empty_res["success"])

        # Fallback from whisper-large-v3-turbo (429 twice) -> whisper-large-v3 (200)
        class _FakeWhisperResp:
            def __init__(self, status_code: int, payload: dict | None = None, text: str = "") -> None:
                self.status_code = status_code
                self._payload = payload or {}
                self.text = text or json.dumps(self._payload)

            def json(self) -> dict:
                return self._payload

        responses = [
            _FakeWhisperResp(429, text="rate limited"),
            _FakeWhisperResp(429, text="rate limited"),
            _FakeWhisperResp(200, {"text": "2 मैगी और 1 दूध"}),
        ]
        seen_mimes: list[str] = []

        def _fake_post(*args, **kwargs):
            files = kwargs.get("files") or {}
            if "file" in files:
                seen_mimes.append(files["file"][2])
            return responses.pop(0)

        audio_sample = b"OggS" + b"\x00" * 128
        with (
            patch.dict(os.environ, {"GROQ_API_KEY": "gsk_dummy"}),
            patch("utils.voice.httpx.post", side_effect=_fake_post),
        ):
            res = transcribe_voice_audio(audio_sample, filename="customer.ogg", db_path=self.db_path)

        self.assertTrue(res["success"])
        self.assertEqual(res["model_used"], "whisper-large-v3")
        self.assertEqual(res["text"], "2 मैगी और 1 दूध")
        self.assertTrue(res["has_devanagari"])
        self.assertIn("doodh", res["romanized_text"].lower())
        self.assertIn("doodh", res["agent_text"].lower())
        self.assertTrue(all(m == "audio/ogg" for m in seen_mimes))

        # Backwards-compatible Khata audio wrapper delegates through shared engine
        with (
            patch.dict(os.environ, {"GROQ_API_KEY": "gsk_dummy"}),
            patch("utils.voice.httpx.post", return_value=_FakeWhisperResp(200, {"text": "Ramesh ne 200 diye"})),
        ):
            kh_res = transcribe_khata_audio(audio_sample, filename="khata.wav")
        self.assertTrue(kh_res["success"])
        self.assertEqual(kh_res["text"], "Ramesh ne 200 diye")

    def test_telegram_voice_audio_videonote_and_transcribe_caption(self) -> None:
        from interfaces import telegram_bot
        from agent.orchestrator import AgentTurnResult

        class _FakeTgFile:
            def __init__(self, data: bytes) -> None:
                self._data = data

            async def download_as_bytearray(self) -> bytearray:
                return bytearray(self._data)

        class _FakeBot:
            async def get_file(self, file_id: str) -> _FakeTgFile:
                return _FakeTgFile(b"OggS" + b"\x01" * 128)

        class _FakeCtx:
            bot = _FakeBot()

        class _FakeUser:
            id = 555666777

        # 1) Normal customer voice note -> speech converted to text -> AGENT responds with Heard + reply
        voice_replies: list[str] = []

        class _FakeVoiceObj:
            file_id = "voice_1"
            file_size = 512

        class _FakeVoiceMsg:
            voice = _FakeVoiceObj()
            audio = None
            video_note = None
            caption = ""
            chat = None

            async def reply_text(self, text: str, **kwargs) -> None:
                voice_replies.append(text)

        class _FakeUpdateVoice:
            effective_user = _FakeUser()
            message = _FakeVoiceMsg()

        agent_mock = AsyncMock(
            return_value=AgentTurnResult(
                reply="Added 2 Maggi to your quote!",
                model_used="openai/gpt-oss-20b",
            )
        )
        with (
            patch("interfaces.telegram_bot.transcribe_voice_audio", return_value={
                "success": True,
                "text": "Bhaiya 2 Maggi bhej do",
                "romanized_text": "Bhaiya 2 Maggi bhej do",
                "agent_text": "Bhaiya 2 Maggi bhej do",
                "has_devanagari": False,
                "model_used": "whisper-large-v3-turbo",
            }),
            patch.object(telegram_bot.AGENT, "handle_message", agent_mock),
        ):
            asyncio.run(telegram_bot.handle_voice(_FakeUpdateVoice(), _FakeCtx()))  # type: ignore[arg-type]

        self.assertEqual(len(voice_replies), 1)
        self.assertIn('Heard: "Bhaiya 2 Maggi bhej do"', voice_replies[0])
        self.assertIn("Added 2 Maggi to your quote!", voice_replies[0])
        agent_mock.assert_awaited_once()

        # 2) Audio clip with /transcribe caption -> returns pure text without running agent
        transcribe_replies: list[str] = []

        class _FakeAudioObj:
            file_id = "audio_1"
            file_name = "memo.mp3"
            file_size = 512

        class _FakeAudioMsg:
            voice = None
            audio = _FakeAudioObj()
            video_note = None
            caption = "/transcribe"
            chat = None

            async def reply_text(self, text: str, **kwargs) -> None:
                transcribe_replies.append(text)

        class _FakeUpdateAudio:
            effective_user = _FakeUser()
            message = _FakeAudioMsg()

        agent_mock_2 = AsyncMock()
        seen_filenames: list[str] = []

        def _fake_transcribe(data: bytes, **kwargs):
            seen_filenames.append(kwargs.get("filename", ""))
            return {
                "success": True,
                "text": "Deliver 1 Atta pack today",
                "romanized_text": "Deliver 1 Atta pack today",
                "agent_text": "Deliver 1 Atta pack today",
                "has_devanagari": False,
                "model_used": "whisper-large-v3-turbo",
            }

        with (
            patch("interfaces.telegram_bot.transcribe_voice_audio", side_effect=_fake_transcribe),
            patch.object(telegram_bot.AGENT, "handle_message", agent_mock_2),
        ):
            asyncio.run(telegram_bot.handle_voice(_FakeUpdateAudio(), _FakeCtx()))  # type: ignore[arg-type]

        self.assertEqual(seen_filenames, ["memo.mp3"])
        self.assertEqual(len(transcribe_replies), 1)
        self.assertIn("Transcript (whisper-large-v3-turbo):", transcribe_replies[0])
        self.assertIn("Deliver 1 Atta pack today", transcribe_replies[0])
        agent_mock_2.assert_not_awaited()


class WhatsAppIntegrationAndBillFixTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "whatsapp_test.db"
        seed_test_store(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_whatsapp_webhook_verify_signature_and_payload_processing(self) -> None:
        import hashlib
        import hmac
        from starlette.testclient import TestClient
        from agent.orchestrator import AgentTurnResult
        from interfaces import whatsapp_bot

        whatsapp_bot._SEEN_IDS_QUEUE.clear()
        whatsapp_bot._SEEN_IDS_SET.clear()

        env_vars = {
            "KIRANA_DB_PATH": str(self.db_path),
            "WHATSAPP_VERIFY_TOKEN": "kirana_verify_123",
            "WHATSAPP_APP_SECRET": "app_secret_xyz",
            "WHATSAPP_ACCESS_TOKEN": "wa_tok_dummy",
            "WHATSAPP_PHONE_NUMBER_ID": "1591518254033954",
            "ADMIN_MASTER_KEY": "secret999",
        }
        with patch.dict(os.environ, env_vars), patch.object(whatsapp_bot, "seed_database"):
            client = TestClient(whatsapp_bot.app)
            h_res = client.get("/health")
            self.assertEqual(h_res.status_code, 200)
            self.assertTrue(h_res.json()["whatsapp_configured"])

            bad_verify = client.get(
                "/webhook",
                params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "CHAL_1"},
            )
            self.assertEqual(bad_verify.status_code, 403)

            ok_verify = client.get(
                "/webhook",
                params={"hub.mode": "subscribe", "hub.verify_token": "kirana_verify_123", "hub.challenge": "CHAL_1"},
            )
            self.assertEqual(ok_verify.status_code, 200)
            self.assertEqual(ok_verify.text, "CHAL_1")

            payload = {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "contacts": [{"wa_id": "919448768611", "profile": {"name": "Amit"}}],
                                    "messages": [
                                        {
                                            "from": "919448768611",
                                            "id": "wamid.MSG1",
                                            "type": "text",
                                            "text": {"body": "Need 2 Maggi"},
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ],
            }
            raw_body = json.dumps(payload).encode("utf-8")
            bad_post = client.post(
                "/webhook",
                content=raw_body,
                headers={"X-Hub-Signature-256": "sha256=deadbeef"},
            )
            self.assertEqual(bad_post.status_code, 403)

            valid_sig = "sha256=" + hmac.new(b"app_secret_xyz", raw_body, hashlib.sha256).hexdigest()
            with patch.object(whatsapp_bot, "process_whatsapp_event", new=AsyncMock(return_value="ok")) as proc_mock:
                ok_post = client.post(
                    "/webhook",
                    content=raw_body,
                    headers={"X-Hub-Signature-256": valid_sig},
                )
                self.assertEqual(ok_post.status_code, 200)
                self.assertEqual(ok_post.json()["status"], "accepted")
                self.assertEqual(proc_mock.await_count, 1)

            # Direct payload processing: text + duplicate dedup + voice note + /unlock command
            sent_messages: list[tuple[str, str]] = []

            def _fake_send(to_id: str, text: str):
                sent_messages.append((to_id, text))
                return True, "delivered_whatsapp"

            whatsapp_bot._SEEN_IDS_QUEUE.clear()
            whatsapp_bot._SEEN_IDS_SET.clear()
            agent_mock = AsyncMock(
                return_value=AgentTurnResult(reply="Maggi added to quote!", model_used="openai/gpt-oss-20b")
            )
            with (
                patch("interfaces.whatsapp_bot.mark_whatsapp_message_read"),
                patch("interfaces.whatsapp_bot.send_whatsapp_text", side_effect=_fake_send),
                patch.object(whatsapp_bot.AGENT, "handle_message", agent_mock),
            ):
                r_first = asyncio.run(whatsapp_bot.process_whatsapp_payload(payload))
                r_dup = asyncio.run(whatsapp_bot.process_whatsapp_payload(payload))
            self.assertEqual(len(r_first), 1)
            self.assertEqual(r_dup, [])
            self.assertEqual(sent_messages[0], ("wa:919448768611", "Maggi added to quote!"))

            voice_payload = {
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "messages": [
                                        {
                                            "from": "919448768611",
                                            "id": "wamid.VOICE1",
                                            "type": "audio",
                                            "audio": {"id": "media_99"},
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ]
            }
            sent_messages.clear()
            with (
                patch("interfaces.whatsapp_bot.mark_whatsapp_message_read"),
                patch("interfaces.whatsapp_bot.download_whatsapp_media", return_value=(b"OggS" + b"\x00" * 100, "wa_voice.ogg", None)),
                patch(
                    "interfaces.whatsapp_bot.transcribe_voice_audio",
                    return_value={
                        "success": True,
                        "text": "Bhaiya 1 Milk dena",
                        "agent_text": "Bhaiya 1 Milk dena",
                        "has_devanagari": False,
                        "model_used": "whisper-large-v3-turbo",
                    },
                ),
                patch("interfaces.whatsapp_bot.send_whatsapp_text", side_effect=_fake_send),
                patch.object(whatsapp_bot.AGENT, "handle_message", agent_mock),
            ):
                v_replies = asyncio.run(whatsapp_bot.process_whatsapp_payload(voice_payload))
            self.assertEqual(len(v_replies), 1)
            self.assertIn('Heard: "Bhaiya 1 Milk dena"', sent_messages[0][1])

            # /unlock & /myid admin check on WhatsApp
            unlock_payload = {
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "messages": [
                                        {
                                            "from": "919448768611",
                                            "id": "wamid.CMD1",
                                            "type": "text",
                                            "text": {"body": "/unlock secret999"},
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ]
            }
            sent_messages.clear()
            with (
                patch("interfaces.whatsapp_bot.mark_whatsapp_message_read"),
                patch("interfaces.whatsapp_bot.send_whatsapp_text", side_effect=_fake_send),
            ):
                u_replies = asyncio.run(whatsapp_bot.process_whatsapp_payload(unlock_payload))
            self.assertIn("UNLOCKED", u_replies[0])
            self.assertTrue(db_tools.is_admin_user("wa:919448768611", db_path=self.db_path))

    def test_whatsapp_channel_notifications_invoices_and_generate_bill_quantity_key(self) -> None:
        # 1) Create WhatsApp customer & place order using LLM-style `"quantity"` key
        wa_tid = "wa:919876543210"
        prof = db_tools.save_customer_profile(
            telegram_id=wa_tid,
            name="Priya Sharma",
            phone="9876543210",
            address="Flat 301, Koramangala 4th Block, Bengaluru 560034",
            db_path=self.db_path,
        )
        self.assertTrue(prof["profile_completed"])

        bill = db_tools.generate_bill(
            telegram_id=wa_tid,
            items=[{"item_id": 2, "quantity": 2}],
            confirm_order=True,
            db_path=self.db_path,
        )
        self.assertTrue(bill["success"], msg=f"generate_bill failed: {bill}")
        self.assertEqual(bill["line_items"][0]["qty"], 2)
        oid = bill["order_id"]

        # 2) Order status update routes notification cleanly to WhatsApp
        wa_texts: list[tuple[str, str]] = []

        def _fake_wa_text(to_id: str, msg: str):
            wa_texts.append((to_id, msg))
            return True, "delivered_whatsapp"

        with patch("mcp_server.tools.send_whatsapp_text", side_effect=_fake_wa_text):
            st_res = db_tools.update_order_status(oid, "out_for_delivery", notify_customer=True, db_path=self.db_path)
        self.assertTrue(st_res["success"])
        self.assertEqual(st_res["customer_notification"]["channel"], "whatsapp")
        self.assertEqual(wa_texts[0][0], wa_tid)
        self.assertIn("OUT FOR DELIVERY", wa_texts[0][1])

        # 3) PDF invoice send routes document via WhatsApp Cloud API
        wa_docs: list[tuple[str, str, str]] = []

        def _fake_wa_doc(to_id: str, path: Path, caption: str = ""):
            wa_docs.append((to_id, path.name, caption))
            return True, "delivered_whatsapp"

        with patch("mcp_server.tools.send_whatsapp_document", side_effect=_fake_wa_doc):
            pdf_res = db_tools.send_invoice_pdf(oid, recipient_telegram_id=wa_tid, db_path=self.db_path)
        self.assertTrue(pdf_res["success"])
        self.assertEqual(wa_docs[0][0], wa_tid)
        self.assertTrue(wa_docs[0][1].endswith(".pdf"))

        # 4) Admin new-order notifications send text only by default (no unsolicited PDF push)
        with (
            patch.dict(os.environ, {"ADMIN_TELEGRAM_IDS": "999001", "AUTO_SEND_ADMIN_INVOICE_PDF": ""}),
            patch("mcp_server.tools._send_channel_api_message", return_value=(True, "delivered_telegram")) as msg_mock,
            patch("mcp_server.tools._send_channel_api_document") as doc_mock,
        ):
            confirmed2 = db_tools.generate_bill(
                telegram_id=wa_tid,
                items=[{"item_id": 2, "qty": 1}],
                confirm_order=True,
                db_path=self.db_path,
            )
            self.assertTrue(confirmed2["success"])
            msg_mock.assert_called_once()
            doc_mock.assert_not_called()

        # 5) Admin 'all' inventory listing vs strict customer isolation, SQL safety & full schema descriptions
        admin_all = db_tools.check_inventory(["all"], include_stock_counts=True, db_path=self.db_path)
        self.assertTrue(admin_all["results"][0]["found"])
        self.assertGreaterEqual(len(admin_all["results"][0]["all_items"]), 3)
        cust_all = db_tools.check_inventory(["all"], include_stock_counts=False, db_path=self.db_path)
        self.assertNotIn("all_items", cust_all["results"][0])

        upd_res = db_tools.update_inventory_stock([{"item_id": 2, "quantity": 1}], db_path=self.db_path)
        self.assertTrue(upd_res["success"])

        ok_q = db_tools.run_admin_readonly_query("SELECT 'a;b' AS safe_semi", db_path=self.db_path)
        self.assertTrue(ok_q["success"])
        bad_c = db_tools.run_admin_readonly_query("SELECT 1 -- comment", db_path=self.db_path)
        self.assertFalse(bad_c["success"])

        # WhatsApp delivery-status webhook callbacks return 200 accepted cleanly without generating replies
        from interfaces import whatsapp_bot
        status_only_payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.1", "status": "delivered"}]}}]}]}
        self.assertEqual(asyncio.run(whatsapp_bot.process_whatsapp_payload(status_only_payload)), [])

        # MCP -> Groq schema descriptions retain full parameter instructions beyond 95 chars
        async def _check_schema() -> None:
            async with open_kirana_mcp_session(self.db_path) as session:
                tools_resp = await session.list_tools()
                gtools = mcp_tools_to_groq_tools(tools_resp.tools, is_admin=True)
                by_name = {t["function"]["name"]: t["function"]["description"] for t in gtools}
                self.assertIn("qty", by_name["generate_bill"])
                self.assertIn("order_items", by_name["run_admin_readonly_query"])

        asyncio.run(_check_schema())


if __name__ == "__main__":
    unittest.main()

"""Unit and integration tests for the Kirana Mobile Admin REST & WebSocket API."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from openpyxl import load_workbook
from starlette.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.orchestrator import AgentTurnResult  # noqa: E402
from api import server as api_server  # noqa: E402
from tests.fixtures import seed_test_store  # noqa: E402


class MobileAdminApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "api_test.db"
        seed_test_store(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_auth_guards_and_websocket_live_pulse(self) -> None:
        with patch.dict(os.environ, {"KIRANA_DB_PATH": str(self.db_path), "ADMIN_MASTER_KEY": ""}):
            client = TestClient(api_server.app)
            h = client.get("/health")
            self.assertEqual(h.status_code, 200)
            self.assertFalse(h.json()["master_key_configured"])
            open_verify = client.post("/api/auth/verify")
            self.assertEqual(open_verify.status_code, 200)
            self.assertTrue(open_verify.json()["ok"])
            with client.websocket_connect("/ws/live") as ws:
                msg = ws.receive_json()
                self.assertEqual(msg["type"], "pulse")
                self.assertEqual(len(msg["pulse"]), 5)

        with patch.dict(os.environ, {"KIRANA_DB_PATH": str(self.db_path), "ADMIN_MASTER_KEY": "pass1234"}):
            client = TestClient(api_server.app)
            bad = client.get("/api/inventory", headers={"Authorization": "Bearer wrong"})
            self.assertEqual(bad.status_code, 401)
            ok = client.post("/api/auth/verify", headers={"Authorization": "Bearer pass1234"})
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.json()["ok"])

            with client.websocket_connect("/ws/live?token=pass1234") as ws:
                msg = ws.receive_json()
                self.assertEqual(msg["type"], "pulse")
                self.assertEqual(len(msg["pulse"]), 5)

    def test_inventory_orders_khata_voice_settings_and_ai_endpoints(self) -> None:
        headers = {"Authorization": "Bearer kirana_key_99"}
        with patch.dict(
            os.environ,
            {
                "KIRANA_DB_PATH": str(self.db_path),
                "ADMIN_MASTER_KEY": "kirana_key_99",
                "TELEGRAM_BOT_TOKEN": "",
                "ADMIN_TELEGRAM_IDS": "777",
            },
        ):
            client = TestClient(api_server.app)

            # 1. Inventory listing, add, adjust, patch, CSV import, delete
            inv = client.get("/api/inventory", headers=headers).json()
            self.assertGreaterEqual(inv["kpis"]["active_products"], 4)

            added = client.post(
                "/api/inventory",
                headers=headers,
                json={
                    "name": "Parle-G Gold 100g",
                    "sku": "BISC-PG-100",
                    "category": "biscuits",
                    "unit": "pack",
                    "price": 10,
                    "stock_qty": 30,
                    "aliases": "parle g, parle biscuit",
                },
            )
            self.assertEqual(added.status_code, 200)
            new_id = added.json()["item"]["item_id"]

            adj = client.post(
                f"/api/inventory/{new_id}/adjust",
                headers=headers,
                json={"delta": -5, "reason": "Damaged pack"},
            )
            self.assertEqual(adj.status_code, 200)
            self.assertEqual(adj.json()["new_stock"], 25)

            patch_res = client.patch(
                f"/api/inventory/{new_id}",
                headers=headers,
                json={"price": 12.0, "aliases": ["parle", "parle g"]},
            )
            self.assertEqual(patch_res.status_code, 200)
            self.assertEqual(patch_res.json()["item"]["price"], 12.0)

            csv_res = client.post(
                "/api/inventory/import-csv",
                headers=headers,
                json={"csv_text": "name,sku,category,unit,price,stock_qty,aliases\nPoha 500g,GRAIN-POHA,grains,pack,42,15,poha"},
            )
            self.assertEqual(csv_res.status_code, 200)
            self.assertEqual(csv_res.json()["added"], 1)

            del_item = client.delete(f"/api/inventory/{new_id}?hard=true", headers=headers)
            self.assertEqual(del_item.status_code, 200)

            # 2. Orders list, detail, status update, PDF invoice, Excel export, delete order
            orders_res = client.get("/api/orders", headers=headers).json()
            self.assertGreaterEqual(len(orders_res["orders"]), 1)
            oid = orders_res["orders"][0]["order_id"]

            detail = client.get(f"/api/orders/{oid}", headers=headers)
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["order"]["order_id"], oid)

            st_up = client.patch(
                f"/api/orders/{oid}/status",
                headers=headers,
                json={"status": "out_for_delivery", "notify_customer": True},
            )
            self.assertEqual(st_up.status_code, 200)
            self.assertEqual(st_up.json()["new_status"], "out_for_delivery")

            pdf_res = client.get(f"/api/orders/{oid}/invoice.pdf", headers=headers)
            self.assertEqual(pdf_res.status_code, 200)
            self.assertTrue(pdf_res.content.startswith(b"%PDF"))

            xlsx_res = client.get("/api/orders/export.xlsx", headers=headers)
            self.assertEqual(xlsx_res.status_code, 200)
            wb = load_workbook(io.BytesIO(xlsx_res.content))
            self.assertIn("Orders Summary", wb.sheetnames)

            # 3. Digital Khata parse, commit, reminder & CSV
            parsed = client.post(
                "/api/khata/parse",
                headers=headers,
                json={"text": "Ramesh ji ne 450 ka saman liya, 200 diye, baaki udhaar"},
            )
            self.assertEqual(parsed.status_code, 200)
            self.assertEqual(parsed.json()["customer_name"], "Ramesh")

            tx = client.post(
                "/api/khata/transactions",
                headers=headers,
                json={
                    "customer_name": "Ramesh",
                    "tx_type": "credit",
                    "total_amount": 450,
                    "paid_amount": 200,
                    "phone": "9811223344",
                },
            )
            self.assertEqual(tx.status_code, 200)
            self.assertEqual(tx.json()["balance_after"], 250.0)

            rem = client.get("/api/khata/reminder?customer_name=Ramesh", headers=headers)
            self.assertEqual(rem.status_code, 200)
            self.assertIn("https://wa.me/919811223344", rem.json()["whatsapp_url"])

            kh_csv = client.get("/api/khata/balances.csv", headers=headers)
            self.assertEqual(kh_csv.status_code, 200)
            self.assertIn("Ramesh", kh_csv.text)

            # 4. Voice transcription endpoint
            with patch(
                "api.server.transcribe_voice_audio",
                return_value={"success": True, "text": "Ramesh ne 100 diye", "model_used": "whisper-large-v3-turbo"},
            ):
                v_res = client.post(
                    "/api/voice/transcribe?mode=khata",
                    headers=headers,
                    files={"file": ("voice.m4a", b"M4A" + b"\x00" * 120, "audio/mp4")},
                )
            self.assertEqual(v_res.status_code, 200)
            self.assertEqual(v_res.json()["text"], "Ramesh ne 100 diye")

            # 5. CRM, settings, and Master Admin chat
            custs = client.get("/api/customers", headers=headers).json()
            self.assertGreaterEqual(len(custs["customers"]), 1)

            cfg = client.get("/api/settings", headers=headers)
            self.assertEqual(cfg.status_code, 200)
            self.assertIn("model_settings", cfg.json())

            with patch.object(
                api_server.AGENT,
                "handle_message",
                new=AsyncMock(return_value=AgentTurnResult(reply="Revenue is ₹120.", model_used="openai/gpt-oss-20b")),
            ):
                chat_res = client.post(
                    "/api/admin/chat",
                    headers=headers,
                    json={"message": "What is today revenue?", "session_id": "mob1"},
                )
            self.assertEqual(chat_res.status_code, 200)
            self.assertEqual(chat_res.json()["reply"], "Revenue is ₹120.")


if __name__ == "__main__":
    unittest.main()

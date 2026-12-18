# COTTOINK - MC

Odoo 17 custom addons untuk PT Cottoink Duo Kreasiondo (Main Center / Master Console).

## Workflow

- Branch `main`, tanpa branch lain dan tanpa PR. Commit langsung ke `main`, `git pull` dulu sebelum `git push`.
- Setiap push ke `main` yang mengubah `custom_addon/**` memicu deploy otomatis (lihat bagian Deploy).
- Format commit: `[TAG] modul: subjek singkat`. Tag yang dipakai: `ADD`, `FIX`, `IMP`, `REF`, `REM`, `REV`, `MOV`, `I18N`, `PERF`.
- Sebelum push, jalankan pengecekan di bagian Standar Kode.
- Jangan commit `__pycache__/`, `*.pyc`, dump database, atau file berisi password.

## Environment

- **Odoo:** CE 17.0 (build 20250624), path addons `custom_addon/`.
- **Database:** `cdk_testing_2026` (dari workflow deploy).
- **Python:** 3.10+ (syntax dicek di 3.10 dan 3.12; versi di server belum diverifikasi).
- **PostgreSQL:** 12+ (syarat Odoo 17; dites di 14).
- **Paket Python** (dari import yang ter-load): `matplotlib`, `reportlab`, `xlsxwriter`, `pytz`; `xlrd` diminta manifest `report_xlsx`.
  Opsional (import dijaga `try/except ImportError`): `papersize`, `pywin32` (daftar printer di Windows).
- **wkhtmltopdf:** 0.12.5 patched qt (rekomendasi Odoo 17, dipakai `report_pos` untuk PDF).

## Modul

Modul buatan sendiri (ikut standar kode):

| Modul | Fungsi |
|---|---|
| `dev_pos` | Inti integrasi POS: API untuk SAP/Netsuite, sync Master Console ↔ Store, Log Note, End Shift, print barcode. |
| `report_pos` | Laporan penjualan: Detail, Recap, Spending, Hourly (Category / Payment / Contribution), Loyalty Customer, Cashier Transaction, Settlement End of Shift / Day, Stock Counting. |
| `vit_transfer_request` | Transfer Request → TS Out; TS In dibuat otomatis saat TS Out divalidasi. Ada API `/api/transfer_request`. |
| `vit_report_to_pending` | Laporan Excel TS Out yang belum diproses TS In. |
| `vit_backdate` | Backdate SO, Delivery, Invoice, dan picking manual mengikuti tanggal dokumen. |
| `vit_pos_shipping_label` | Label pengiriman (PDF A6) untuk PoS Order. |

Modul pihak ketiga (jangan diformat ulang, supaya diff dengan upstream tetap bersih):
`web_responsive`, `report_xlsx`, `stock_no_negative`, `pos_session_sequence` (OCA), `query_deluxe` (Yvan Dotet).
Warna brand `web_responsive` diatur di `web_responsive/static/src/scss/brand_variables.scss`.

## API (modul `dev_pos`)

- Semua endpoint di bawah `/api/...`, dibuat oleh `controller/api_GET_for_SAP.py`, `api_POST_for_SAP.py`, dan `api_PATCH_for_Odoo.py`.
- Token dicek di `api_utils.py` untuk client bernama `Odoo`, `SAP`, dan `Netsuite`.
- Cakupan: master (item, customer, pricelist, UoM, lokasi, tax, dll.) dan transaksi (POS order, purchase order, goods receipt/issue, transfer stock, invoice, credit memo, manufacture/unbuild order).

## Sync Master Console ↔ Store

- Koneksi ke server store diatur di menu **Master Configurasi > Konfigurasi Server** (`setting.config`).
- Sync dijalankan manual dari dua menu di bawah **Master Configurasi**: **Master Console-Store** dan **Store-Master Console** (tombol Start). Sisi MC yang menjalankan sync; sisi store hanya menerima.
- Tidak ada `ir.cron` di modul mana pun di repo ini. Kalau mau otomatis, harus dijadwalkan dari luar Odoo (belum diverifikasi bagaimana di server).
- Setiap sync mengirim kredensial koneksi MC ke parameter sistem `integrasi_pos.mc_connection` di store, dipakai store untuk cek coupon real-time.
- Error dan status sync dicatat di model `log.note`.

## Deploy (GitHub Actions)

- Workflow: `.github/workflows/deploy-mc.yml`, runner self-hosted Windows (label `mc`), server `172.16.151.29`.
- Trigger: push ke `main` yang mengubah `custom_addon/**`, atau manual lewat `workflow_dispatch`.
- Urutan: copy `custom_addon/` ke server → stop service Odoo → `odoo-bin -i <INSTALL_MODULES> -u <MODULES> --stop-after-init` → start service → health check `/web/login`.
- Daftar modul yang di-upgrade/install ada di `env` workflow (`MODULES`, `INSTALL_MODULES`). Itu satu-satunya sumber yang benar, jangan disalin ke README.
- Cara pasang runner: `docs/tutorial_self_hosted_runner.txt`.

## Standar Kode

Acuan: standar Odoo 17 (`ruff.toml` di `odoo/odoo` branch `17.0` dan Odoo Coding Guidelines).
Yang diwajibkan sekarang adalah subset aturan yang sifatnya format, bukan logika. Seluruh modul buatan sendiri sudah bersih dari aturan ini.

**Python**

- Indentasi 4 spasi, tanpa trailing whitespace (`W291`, `W293`), file diakhiri satu newline (`W292`, `W391`).
- 2 baris kosong sebelum `class`/`def` top-level, 1 baris kosong antar method (`E301`–`E306`).
- Spasi sekitar operator, koma, dan komentar inline (`E2xx`). Komentar inline diawali 2 spasi lalu `# `.
- Import diurutkan (`I001`): stdlib → third-party → `odoo` → `odoo.addons` → relatif. Tanpa import yang tidak dipakai (`F401`).
- Trailing comma di literal/argumen multi-baris (`COM812`). Tanpa f-string tanpa placeholder (`F541`). Tanpa `# -*- coding: utf-8 -*-` (`UP009`).

**Konvensi Odoo (untuk kode baru; tidak dicek otomatis)**

- Model baru wajib punya `_description`. Yang belum punya: `master.type`, `product.template`/`product.product` (file `models/product_template.py`), `customer.group`, `mrp.unbuild.line`.
- Nama method: `_compute_<field>`, `_onchange_<field>`, `_check_<nama>` (constraint), `action_<nama>` (tombol).
- Field relasi diakhiri `_id` / `_ids`.
- View list memakai `<tree>` (Odoo 17). Kondisi tampilan memakai `invisible="..."`/`readonly="..."`, bukan `attrs=` (masih ada 1 sisa di `views/views_pos_order.xml`).
- Tanpa trailing whitespace di XML dan newline di akhir file (dicek oleh perintah `git grep` di bawah).

**Cek sebelum push** (ruff 0.17.8; `pip install ruff`), jalankan dari root repo:

```bash
RULES=W291,W293,W292,W391,E301,E302,E303,E304,E305,E306,E201,E202,E203,E211,E221,E222,E225,E226,E227,E228,E231,E241,E261,E262,E271,E272,E275,I001,F401,F541,UP009,COM812

ruff check --isolated --preview --select "$RULES" \
  --config 'lint.isort.known-first-party=["odoo"]' \
  --config 'lint.isort.known-local-folder=["odoo.addons"]' \
  --config 'lint.per-file-ignores={"**/__init__.py"=["I001","F401"]}' \
  --extend-exclude web_responsive --extend-exclude report_xlsx \
  --extend-exclude stock_no_negative --extend-exclude pos_session_sequence \
  --extend-exclude query_deluxe \
  custom_addon

git grep -nIE '[[:space:]]+$' -- 'custom_addon/*.xml' \
  ':!*/static/*' ':!custom_addon/web_responsive' ':!custom_addon/report_xlsx' \
  ':!custom_addon/stock_no_negative' ':!custom_addon/pos_session_sequence' \
  ':!custom_addon/query_deluxe'
```

Perintah pertama harus menampilkan `All checks passed!`, perintah kedua tidak boleh menampilkan apa pun.
Untuk merapikan otomatis, tambahkan `--fix` pada perintah ruff. Setelah itu cek ulang `git diff`, karena `--fix` juga menghapus import yang tidak dipakai.

**Belum dipenuhi (butuh ubah logika, dikerjakan terpisah per modul):** `print()` dan `logging` dengan f-string,
`except Exception` / bare `except`, variabel tidak terpakai (`F841`), nama tidak terdefinisi (`F821`) di `controller/data_transaksi.py`
dan `controller/data_transaksiMCtoSS.py`, serta file yang tidak di-import dari `__init__.py` (`controller/abhi.py`, `controller/tes.py`,
`controller/sales_report.py`, `controller/set_logging.py`, `models/config.py`). Dua yang terakhir itu satu-satunya pemakai `cryptography`.
Cek lengkap: jalankan ruff dengan `--config ruff.toml` dari `odoo/odoo` branch `17.0`.

## Catatan

- `custom_addon/dev_pos/models/config.json` ter-track di git dan berisi username/password server. Tidak ada kode yang ter-load yang membacanya. Sebaiknya dikeluarkan dari repo (`git rm --cached` + `.gitignore`) dan password diganti.

---
*Visi Intech*

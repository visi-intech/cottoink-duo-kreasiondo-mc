# COTTOINK - MC
Odoo 17 Custom Addons for PT Cottoink Duo Kreasiondo (Main Center)

## Workflow for Technical Member
- Default branch: `main`
- Before doing development, checkout from `main`. Use naming branch rule.
- Flag development status on project management tool.
- Use pre-commit before commit.
- Testing features on localhost or development server.
- Create 'Pull Request' from feature branch to `main`.
- Deploy to server via CI/CD (GitHub Actions) after PR merged.

## Workflow for Lead Technical
- Manage repository structure and CI/CD pipelines.
- Review and manage Pull Requests from technical members.
- Deploy to production and update task status to 'Done'.

# Naming Branch
Convention for branch naming:
- `feat-nama_feature`: New feature (e.g., `17.0-feat-add_sap_api`)
- `imp-feature_apa`: Improvements (e.g., `17.0-imp-optimize_sales_report`)
- `fix-feature_apa`: Bug fixes (e.g., `17.0-fix-pos_sync_error`)
- `refactor-feature_apa`: Code refactoring (e.g., `17.0-refactor-itr_logic`)

## Repositories & Database
- **Odoo version:** Odoo CE 17.0 (20250624)
- **Database (Dev/Testing):** `cdk_testing_2026`
- **Modules path:** `custom_addon/`

## Deployment Status (GitHub Actions)
- Deployment triggered on `push` to `main` for changes inside `custom_addon/`.
- CI runs `-u` for: `dev_pos,report_pos,vit_transfer_request,stock_no_negative,pos_session_sequence,web_responsive`.

## Features Summary (Main Center)
1. **Inventory Transfer Request (ITR):** Workflow Transfer Request -> Transfer Out -> Transfer In (automatic).
2. **API Services:** 
   - **GET (SAP):** Master data, POS orders, Purchase, Goods Receipt/Issue.
   - **POST/PATCH:** Integration with SAP/Netsuite.
3. **Sales Reporting:** Detail/Recap reports, Hourly contribution, Settlement End of Shift/Day.
4. **Log Note Integration:** Tracking errors during sync and API processes.

## Required Environment
- **Python:** 3.12+
- **PostgreSQL:** 15+
- **Packages:** `requests`, `pytz`, `xlsxwriter`, `reportlab`, `cryptography`
- **wkhtmltopdf:** 0.12.5 (with patched qt)

## Folder Structure
- `custom_addon/dev_pos`: Core POS integration & API.
- `custom_addon/report_pos`: Detailed sales and accounting reports.
- `custom_addon/vit_transfer_request`: Inter-warehouse transfer logic (ITR).
- `custom_addon/web_responsive`: UI brand customization (Green theme).

---
*Visi Intech*

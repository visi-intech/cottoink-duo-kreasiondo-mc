/** @odoo-module **/
// User menu: "Documentation", "Support" dan "My Odoo.com account" diarahkan
// ke portal support POSVIT. Key asli di core: documentation, support, odoo_account.
import { registry } from "@web/core/registry";
import { browser } from "@web/core/browser/browser";
import { _t } from "@web/core/l10n/translation";
import "@web/webclient/user_menu/user_menu_items";

const POSVIT_URL = "https://visiintechsupport.odoo.com/";

function posvitItem(id, description, sequence) {
    return () => ({
        type: "item",
        id,
        description,
        href: POSVIT_URL,
        callback: () => {
            browser.open(POSVIT_URL, "_blank");
        },
        sequence,
    });
}

const menu = registry.category("user_menuitems");
menu.add("documentation", posvitItem("documentation", _t("Documentation"), 10), { force: true });
menu.add("support", posvitItem("support", _t("Support"), 20), { force: true });
menu.add("odoo_account", posvitItem("account", _t("My POSVIT account"), 60), { force: true });

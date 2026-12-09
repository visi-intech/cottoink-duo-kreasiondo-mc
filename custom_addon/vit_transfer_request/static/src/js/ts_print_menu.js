/** @odoo-module **/
// Menu Print pada TS Out / TS In: hanya tampilkan report "Stock Transfer".
// Report bawaan stock (Picking Operations, Delivery Slip, Packages, dst) disembunyikan khusus
// untuk dokumen TS Out / TS In. Picking tipe lain tidak berubah.

import { patch } from "@web/core/utils/patch";
import { FormController } from "@web/views/form/form_controller";
import { ListController } from "@web/views/list/list_controller";

const STOCK_TRANSFER_REPORT_NAME = "Stock Transfer";

function keepOnlyStockTransfer(items) {
    if (!items || !items.print) {
        return items;
    }
    return {
        ...items,
        print: items.print.filter((action) => action.name === STOCK_TRANSFER_REPORT_NAME),
    };
}

patch(FormController.prototype, {
    get actionMenuItems() {
        const items = super.actionMenuItems;
        const root = this.model.root;
        if (root && root.resModel === "stock.picking" && (root.data.vit_is_ts_out || root.data.vit_is_ts_in)) {
            return keepOnlyStockTransfer(items);
        }
        return items;
    },
});

patch(ListController.prototype, {
    get actionMenuItems() {
        const items = super.actionMenuItems;
        const kind = this.props.context && this.props.context.vit_default_ts_kind;
        if (this.props.resModel === "stock.picking" && (kind === "ts_out" || kind === "ts_in")) {
            return keepOnlyStockTransfer(items);
        }
        return items;
    },
});

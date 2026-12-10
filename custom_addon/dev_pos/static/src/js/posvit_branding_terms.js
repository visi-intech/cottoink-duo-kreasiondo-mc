/** @odoo-module **/
// Ganti semua tulisan "Odoo" yang tampil ke user menjadi "POSVIT".
// Teks di JS (_t) dan teks di template OWL sama-sama lewat translateFn = _t,
// jadi cukup menimpa kamus terjemahan. Setter dibuat no-op supaya
// Object.assign(translatedTerms, ...) dari localization_service tidak menimpa balik.
import { translatedTerms } from "@web/core/l10n/translation";
import { Dialog } from "@web/core/dialog/dialog";

const POSVIT_TERMS = {
    "Odoo Error": "POSVIT Error",
    "Odoo Client Error": "POSVIT Client Error",
    "Odoo Network Error": "POSVIT Network Error",
    "Odoo Server Error": "POSVIT Server Error",
    "Odoo Warning": "POSVIT Warning",
    "Odoo Session Expired": "POSVIT Session Expired",
    "Your Odoo session expired. The current page is about to be refreshed.":
        "Your POSVIT session expired. The current page is about to be refreshed.",
    "Odoo needs your authorization first.": "POSVIT needs your authorization first.",
    "Odoo will not send notifications on this device.": "POSVIT will not send notifications on this device.",
    "Odoo will send notifications on this device!": "POSVIT will send notifications on this device!",
    "Come here often? Install Odoo on your device!": "Come here often? Install POSVIT on your device!",
    "Install Odoo on your device to access it easily. Here are the steps to follow:":
        "Install POSVIT on your device to access it easily. Here are the steps to follow:",
    "Odoo Push notifications have been blocked. Go to your browser settings to allow them.":
        "POSVIT Push notifications have been blocked. Go to your browser settings to allow them.",
    "You need to start Odoo with at least two workers to print a pdf version of the reports.":
        "You need to start POSVIT with at least two workers to print a pdf version of the reports.",
    "IMPORTANT: Bug Report From Odoo Point Of Sale": "IMPORTANT: Bug Report From POSVIT Point Of Sale",
    "Meanwhile connection is back, Odoo Point of Sale will operate limited operations. Check your connection or continue with limited functionalities":
        "Meanwhile connection is back, POSVIT Point of Sale will operate limited operations. Check your connection or continue with limited functionalities",
    "This type of image is not supported for cropping.<br/>If you want to crop it, please first download it from the original source and upload it in Odoo.":
        "This type of image is not supported for cropping.<br/>If you want to crop it, please first download it from the original source and upload it in POSVIT.",
    // Struk POS (core point_of_sale dan custom_receipts_for_pos)
    "Powered by Odoo": "Powered by POSVIT",
    "Odoo Point of Sale": "POSVIT Point of Sale",
    // Dialog upgrade (Settings, fitur Enterprise) dan notifikasi IAP
    "Get this feature and much more with Odoo Enterprise!":
        "Get this feature and much more with POSVIT Enterprise!",
    "Start a Trial at Odoo": "Start a Trial at POSVIT",
    // Layar Import (base_import): tooltip format tanggal / waktu
    "Use YYYY to represent the year, MM for the month and DD for the day. Include separators such as a dot, forward slash or dash. You can use a custom format in addition to the suggestions provided. Leave empty to let Odoo guess the format (recommended)":
        "Use YYYY to represent the year, MM for the month and DD for the day. Include separators such as a dot, forward slash or dash. You can use a custom format in addition to the suggestions provided. Leave empty to let POSVIT guess the format (recommended)",
    "Use HH for hours in a 24h system, use II in conjonction with 'p' for a 12h system. You can use a custom format in addition to the suggestions provided. Leave empty to let Odoo guess the format (recommended)":
        "Use HH for hours in a 24h system, use II in conjonction with 'p' for a 12h system. You can use a custom format in addition to the suggestions provided. Leave empty to let POSVIT guess the format (recommended)",
};

for (const [source, target] of Object.entries(POSVIT_TERMS)) {
    Object.defineProperty(translatedTerms, source, {
        configurable: true,
        enumerable: true,
        get: () => target,
        set: () => {},
    });
}

// Judul default semua Dialog (core: title: "Odoo", bukan lewat _t)
Dialog.defaultProps.title = "POSVIT";

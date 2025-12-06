# -*- coding: utf-8 -*-
{
    "name": "IK Leave Remote Sync",
    "version": "17.0.1.0.0",
    "summary": "Sync approved leaves from Odoo 17 to a remote Odoo 14 server",
    "category": "Human Resources",
    "author": "Kendroo / ChatGPT",
    "website": "https://kendroo.com",
    "license": "LGPL-3",
    "depends": ["hr_holidays"],
    "data": [
        "views/res_config_settings_views.xml",
        "data/ir_cron_leave_remote_sync.xml",
    ],
    "installable": True,
    "application": False,
}

# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    remote_host = fields.Char(
        string="Remote Host (with protocol, e.g. https://remote.example.com)",
        config_parameter="ik_leave_remote_sync.remote_host",
    )
    remote_db = fields.Char(
        string="Remote DB",
        config_parameter="ik_leave_remote_sync.remote_db",
    )
    remote_user = fields.Char(
        string="Remote Username",
        config_parameter="ik_leave_remote_sync.remote_user",
    )
    remote_password = fields.Char(
        string="Remote Password",
        config_parameter="ik_leave_remote_sync.remote_password",
    )

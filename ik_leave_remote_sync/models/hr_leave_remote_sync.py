# -*- coding: utf-8 -*-
import logging
import xmlrpc.client

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class HrLeave(models.Model):
    _inherit = "hr.leave"

    remote_leave_id = fields.Integer(
        string="Remote Leave ID", readonly=True, copy=False
    )

    # ---------------------------------------
    # Helpers
    # ---------------------------------------
    def _get_remote_config(self):
        """Read connection parameters for remote Odoo 14."""
        params = self.env["ir.config_parameter"].sudo()
        host = params.get_param("ik_leave_remote_sync.remote_host")
        db = params.get_param("ik_leave_remote_sync.remote_db")
        user = params.get_param("ik_leave_remote_sync.remote_user")
        password = params.get_param("ik_leave_remote_sync.remote_password")
        if not (host and db and user and password):
            return None
        return {
            "host": host.rstrip("/"),
            "db": db,
            "user": user,
            "password": password,
        }

    def _remote_connect(self, config):
        """Return (uid, models_proxy) for remote server."""
        try:
            common = xmlrpc.client.ServerProxy(
                f"{config['host']}/xmlrpc/2/common"
            )
            uid = common.authenticate(
                config["db"], config["user"], config["password"], {}
            )
            if not uid:
                _logger.error(
                    "Leave remote sync: authentication failed to %s",
                    config["host"],
                )
                return None, None
            models_proxy = xmlrpc.client.ServerProxy(
                f"{config['host']}/xmlrpc/2/object"
            )
            return uid, models_proxy
        except Exception as e:
            _logger.exception("Leave remote sync connection failed: %s", e)
            return None, None

    def _find_remote_employee(self, models_proxy, config, uid, badge):
        """Find remote employee ID by badge (barcode)."""
        if not badge:
            return False
        res = models_proxy.execute_kw(
            config["db"],
            uid,
            config["password"],
            "hr.employee",
            "search_read",
            [[["barcode", "=", badge]]],
            {"fields": ["id"], "limit": 1},
        )
        return res[0]["id"] if res else False

    def _find_remote_leave_type(self, models_proxy, config, uid, leave_type):
        """Find remote leave type by name.

        We assume both servers share the same leave type names.
        """
        if not leave_type:
            return False
        res = models_proxy.execute_kw(
            config["db"],
            uid,
            config["password"],
            "hr.leave.type",
            "search_read",
            [[["name", "=", leave_type.name]]],
            {"fields": ["id"], "limit": 1},
        )
        return res[0]["id"] if res else False

    # ---------------------------------------
    # Core CRUD overrides
    # ---------------------------------------
    @api.model
    def create(self, vals):
        rec = super().create(vals)
        # In case leave is created already approved
        approved_states = ["validate", "validate1"]
        for leave in rec:
            if leave.state in approved_states:
                leave._sync_remote_create()
        return rec

    def write(self, vals):
        approved_states = ["validate", "validate1"]
        # track previous states for state change detection
        previous_states = {r.id: r.state for r in self}
        res = super().write(vals)
        config = self._get_remote_config()
        if not config:
            return res

        for leave in self:
            prev_state = previous_states.get(leave.id)
            # If newly approved and not yet synced, create remote leave
            if (
                leave.state in approved_states
                and prev_state not in approved_states
                and not leave.remote_leave_id
            ):
                leave._sync_remote_create()
            # If already synced and other fields changed, push update
            elif leave.remote_leave_id:
                leave._sync_remote_write(vals)
        return res

    def unlink(self):
        for leave in self:
            leave._sync_remote_unlink()
        return super().unlink()

    # ---------------------------------------
    # Sync methods
    # ---------------------------------------
    def _sync_remote_create(self):
        """Create leaves on remote Odoo 14 when local leave is approved.

        On remote side the leave is created in 'confirm' state (not auto-approved).
        """
        config = self._get_remote_config()
        if not config:
            return

        approved_states = ["validate", "validate1"]

        for leave in self:
            if leave.remote_leave_id:
                continue
            if leave.state not in approved_states:
                # Only sync approved leaves
                continue

            emp = leave.employee_id
            if not emp or not emp.barcode:
                continue

            uid, models_proxy = self._remote_connect(config)
            if not uid:
                continue

            remote_emp_id = self._find_remote_employee(
                models_proxy, config, uid, emp.barcode
            )
            if not remote_emp_id:
                _logger.warning(
                    "Leave remote sync: no remote employee for barcode %s",
                    emp.barcode,
                )
                continue

            remote_leave_type_id = self._find_remote_leave_type(
                models_proxy, config, uid, leave.holiday_status_id
            )
            if not remote_leave_type_id:
                _logger.warning(
                    "Leave remote sync: no remote leave type for %s",
                    leave.holiday_status_id.display_name,
                )
                continue

            vals = {
                "employee_id": remote_emp_id,
                "holiday_status_id": remote_leave_type_id,
                "name": leave.name or "/",
                # Use both request_date_* and date_* when available
                "request_date_from": leave.request_date_from or leave.date_from,
                "request_date_to": leave.request_date_to or leave.date_to,
                "date_from": leave.date_from,
                "date_to": leave.date_to,
                # Always create as 'confirm' on remote
                "state": "confirm",
            }
            try:
                remote_id = models_proxy.execute_kw(
                    config["db"],
                    uid,
                    config["password"],
                    "hr.leave",
                    "create",
                    [vals],
                )
                leave.sudo().write({"remote_leave_id": remote_id})
                _logger.info(
                    "Leave remote sync: remote leave created id=%s for local id=%s",
                    remote_id,
                    leave.id,
                )
            except Exception as e:
                _logger.exception(
                    "Leave remote sync: remote create failed: %s", e
                )

    def _sync_remote_write(self, vals):
        """Update remote leave when local leave is modified."""
        config = self._get_remote_config()
        if not config:
            return

        fields_to_sync = [
            "name",
            "request_date_from",
            "request_date_to",
            "date_from",
            "date_to",
        ]

        for leave in self:
            if not leave.remote_leave_id:
                continue

            uid, models_proxy = self._remote_connect(config)
            if not uid:
                continue

            try:
                upd_vals = {}
                # Only push what has actually changed / is present in vals
                for field_name in fields_to_sync:
                    if field_name in vals:
                        upd_vals[field_name] = leave[field_name]
                if not upd_vals:
                    continue

                models_proxy.execute_kw(
                    config["db"],
                    uid,
                    config["password"],
                    "hr.leave",
                    "write",
                    [[leave.remote_leave_id], upd_vals],
                )
                _logger.info(
                    "Leave remote sync: remote leave updated id=%s",
                    leave.remote_leave_id,
                )
            except Exception as e:
                msg = str(e).lower()
                if "does not exist" in msg or "missing" in msg:
                    _logger.warning(
                        "Leave remote sync: remote leave id=%s missing, recreating",
                        leave.remote_leave_id,
                    )
                    leave.sudo().write({"remote_leave_id": False})
                    leave._sync_remote_create()
                else:
                    _logger.exception(
                        "Leave remote sync: remote update failed: %s", e
                    )

    def _sync_remote_force_update(self):
        """Force full sync of key fields to remote (used by cron)."""
        config = self._get_remote_config()
        if not config:
            return

        for leave in self:
            if not leave.remote_leave_id:
                continue

            uid, models_proxy = self._remote_connect(config)
            if not uid:
                continue

            try:
                upd_vals = {
                    "name": leave.name or "/",
                    "request_date_from": leave.request_date_from or leave.date_from,
                    "request_date_to": leave.request_date_to or leave.date_to,
                    "date_from": leave.date_from,
                    "date_to": leave.date_to,
                }
                models_proxy.execute_kw(
                    config["db"],
                    uid,
                    config["password"],
                    "hr.leave",
                    "write",
                    [[leave.remote_leave_id], upd_vals],
                )
                _logger.info(
                    "Leave remote sync: remote leave force-updated id=%s",
                    leave.remote_leave_id,
                )
            except Exception as e:
                msg = str(e).lower()
                if "does not exist" in msg or "missing" in msg:
                    _logger.warning(
                        "Leave remote sync: remote leave id=%s missing on cron, recreating",
                        leave.remote_leave_id,
                    )
                    leave.sudo().write({"remote_leave_id": False})
                    leave._sync_remote_create()
                else:
                    _logger.exception(
                        "Leave remote sync: remote force update failed: %s", e
                    )

    def _sync_remote_unlink(self):
        """Delete remote leave when local leave is removed."""
        config = self._get_remote_config()
        if not config:
            return

        for leave in self:
            if not leave.remote_leave_id:
                continue

            uid, models_proxy = self._remote_connect(config)
            if not uid:
                continue

            try:
                models_proxy.execute_kw(
                    config["db"],
                    uid,
                    config["password"],
                    "hr.leave",
                    "unlink",
                    [[leave.remote_leave_id]],
                )
                _logger.info(
                    "Leave remote sync: remote leave deleted id=%s",
                    leave.remote_leave_id,
                )
            except Exception as e:
                _logger.exception(
                    "Leave remote sync: remote delete failed: %s", e
                )

    # ---------------------------------------
    # CRON entry point
    # ---------------------------------------
    @api.model
    def cron_leave_remote_sync_hourly(
        self, limit_create=200, limit_update=500
    ):
        """Hourly cron: create & update remote leaves.

        * Create: any approved leave (validate/validate1) with no remote ID.
        * Update: any leave with remote ID.
        """
        config = self._get_remote_config()
        if not config:
            _logger.warning(
                "Leave remote sync: config not set; cron_leave_remote_sync_hourly skipped"
            )
            return

        approved_states = ["validate", "validate1"]

        domain_create = [
            ("remote_leave_id", "=", False),
            ("employee_id", "!=", False),
            ("employee_id.barcode", "!=", False),
            ("state", "in", approved_states),
        ]
        to_create = self.search(domain_create, limit=limit_create)
        if to_create:
            _logger.info(
                "Leave remote sync cron: creating %s remote leaves", len(to_create)
            )
            to_create._sync_remote_create()
        else:
            _logger.debug(
                "Leave remote sync cron: no leaves to create on remote"
            )

        domain_update = [("remote_leave_id", "!=", False)]
        to_update = self.search(domain_update, limit=limit_update)
        if to_update:
            _logger.info(
                "Leave remote sync cron: force-updating %s remote leaves",
                len(to_update),
            )
            to_update._sync_remote_force_update()
        else:
            _logger.debug(
                "Leave remote sync cron: no leaves to update on remote"
            )

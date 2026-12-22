from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


class Picking(models.Model):
    _inherit = 'stock.picking'

    reversal_plan_ids = fields.One2many(
        'gt.transfer.reversal.plan', 'picking_id', groups='stock.group_stock_user')

    reversal_plan_count = fields.Integer(
        compute='_compute_reversal_plan_count', groups='stock.group_stock_user')

    @api.depends('reversal_plan_ids')
    @api.depends_context('uid', 'company')
    def _compute_reversal_plan_count(self):
        counts = dict(self.env['gt.transfer.reversal.plan']._read_group(
            [('picking_id', 'in', self.ids)], ['picking_id'], ['__count']))
        for picking in self:
            picking.reversal_plan_count = counts.get(picking, 0)

    def _check_reversal(self):
        self.ensure_one()
        if not self.env.user.has_group('stock.group_stock_manager'):
            raise AccessError(self.env._("Only inventory managers can plan returns."))
        if not self.exists():
            raise UserError(self.env._("Select an existing transfer."))
        self.check_access('read')
        if self.company_id not in self.env.companies or self.state != 'done':
            raise UserError(self.env._("Select a completed transfer in an active company."))

    def action_plan_reversal(self):
        self._check_reversal()
        return dict(self.action_reversal_history(), views=[(False, 'form')],
                    context={'default_picking_id': self.id})

    def action_reversal_history(self):
        self.ensure_one()
        self.check_access('read')
        self.env['gt.transfer.reversal.plan'].check_access('read')
        action = self.env['ir.actions.actions']._for_xml_id(
            'gt_completed_transfer_reversal_planner.action_plans')
        action['domain'] = [('picking_id', '=', self.id)]
        return action

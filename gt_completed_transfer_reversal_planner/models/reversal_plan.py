from psycopg2.errors import SerializationFailure

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .analysis import Analysis


RESULTS = [('candidate', 'Candidate'), ('partial', 'Partial'), ('blocked', 'Blocked'),
           ('manual_review', 'Manual review'), ('no_action', 'No action')]


class StockVisibility(models.AbstractModel):
    _name = 'gt.reversal.visibility'
    _description = 'Reversal Evidence Access'

    @api.model
    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if self.env.su or domain.is_false():
            return domain
        # A historical quantity can derive from records no longer linked to
        # the plan. Fail closed under narrower than standard stock visibility,
        # including searches, exports, aggregates and direct record reads.
        companies = self.env.companies.ids
        for model in ('stock.picking', 'stock.move', 'stock.move.line',
                      'stock.quant', 'stock.lot', 'stock.location'):
            shared = model not in ('stock.picking', 'stock.move')
            expected = fields.Domain('company_id', 'in', companies + ([False] if shared else []))
            if self.env[model]._access_domain('read') != expected:
                return domain & fields.Domain('id', '=', 0)
        company = (fields.Domain('company_id', 'parent_of', companies)
                   | fields.Domain('company_id', '=', False))
        expected = {
            'product.template': company,
            'product.product': fields.Domain('product_tmpl_id', 'any', company),
            'res.partner': fields.Domain('partner_share', '=', False) | company,
            'uom.uom': fields.Domain.TRUE,
        }
        if any(self.env[name]._access_domain('read') != rule for name, rule in expected.items()):
            return domain & fields.Domain('id', '=', 0)
        return domain


class Plan(models.Model):
    _inherit = 'gt.reversal.visibility'
    _name = 'gt.transfer.reversal.plan'
    _description = 'Transfer Reversal Plan'
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(required=True, readonly=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    picking_id = fields.Many2one('stock.picking', required=True, check_company=True,
                                 ondelete='restrict', index=True)
    reason = fields.Text(required=True)
    requested_by_id = fields.Many2one('res.users', readonly=True)
    state = fields.Selection([('draft', 'Draft'), ('analyzed', 'Analyzed'),
                              ('archived', 'Archived')], default='draft', readonly=True)
    analyzed_at = fields.Datetime(readonly=True)
    analysis_revision = fields.Integer(readonly=True)
    analysis_status = fields.Selection(RESULTS, readonly=True)
    analysis_summary = fields.Text(readonly=True)
    has_blockers = fields.Boolean(readonly=True)
    has_manual_review = fields.Boolean(readonly=True)
    line_ids = fields.One2many('gt.transfer.reversal.plan.line', 'plan_id', readonly=True)
    step_ids = fields.One2many('gt.transfer.reversal.step', 'plan_id', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        clean = self.with_context({}, allowed_company_ids=self.env.companies.ids)
        values = []
        for vals in vals_list:
            if vals.keys() - {'picking_id', 'reason'}:
                raise AccessError(self.env._("Only the transfer and reason may be supplied."))
            reason = (vals.get('reason') or '').strip()
            if not reason or not vals.get('picking_id'):
                raise ValidationError(self.env._("Enter a transfer and correction reason."))
            picking = clean.env['stock.picking'].browse(vals['picking_id'])
            picking._check_reversal()
            values.append(dict(name=picking.name, picking_id=picking.id, reason=reason,
                               company_id=picking.company_id.id, requested_by_id=self.env.uid))
        with self.env.cr.savepoint():
            plans = super(Plan, clean).create(values)
            for plan in plans:
                plan._analyze()
        return plans.with_env(self.env)

    def write(self, vals):
        if vals:
            raise AccessError(self.env._("Saved plans are immutable. Use Refresh Analysis."))
        return True

    def unlink(self):
        raise AccessError(self.env._("Archive the plan to preserve its history."))

    def _locked(self):
        self.ensure_one()
        self.check_access('write')
        clean = self.with_context({}, allowed_company_ids=self.env.companies.ids)
        if not clean.try_lock_for_update():
            raise UserError(self.env._("Plan busy. Reload and retry."))
        clean.env.invalidate_all()
        clean.picking_id._check_reversal()
        if clean.state == 'archived':
            raise UserError(self.env._("Archived plans cannot be changed."))
        return clean

    def action_archive_plan(self):
        with self.env.cr.savepoint():
            return super(Plan, self._locked()).write({'state': 'archived'})

    def action_refresh(self):
        try:
            with self.env.cr.savepoint():
                self._locked()._analyze()
        except SerializationFailure as exc:
            raise UserError(self.env._("Refresh failed due to concurrent changes. Reload.")) from exc
        except AccessError as exc:
            raise AccessError(self.env._("Refresh failed. Check access to the plan and stock records.")) from exc
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def _analyze(self):
        engine = Analysis(self.picking_id)
        lines, steps, summary = engine.run()
        self.step_ids._discard()
        self.line_ids._discard()
        self.line_ids._generate([dict(line, plan_id=self.id) for line in lines])
        # Batch independent steps at each prerequisite depth.
        created = {}
        levels = {}
        batches = {}
        for seq, step in enumerate(steps, 1):
            parent = step.pop('requires', None)
            level = levels[seq] = levels[parent] + 1 if parent else 0
            batches.setdefault(level, []).append((seq, parent, step))
        for batch in batches.values():
            records = self.step_ids._generate([
                dict(step, plan_id=self.id, sequence=seq,
                     prerequisite_id=created[parent] if parent else False)
                for seq, parent, step in batch])
            created.update((item[0], record.id) for item, record in zip(batch, records))
        # Re-read in sequence order after creating by prerequisite depth.
        self.invalidate_recordset(['step_ids'])
        super().write(dict(
            name=f'{self.picking_id.name} / #{self.id}', state='analyzed',
            analyzed_at=fields.Datetime.now(), analysis_revision=self.analysis_revision + 1,
            analysis_summary=summary, analysis_status=engine.status(lines),
            has_blockers=any(x['blocked_qty'] for x in lines),
            has_manual_review=any(x['review_qty'] for x in lines)))


class Snapshot(models.AbstractModel):
    _name = 'gt.reversal.snapshot'
    _inherit = 'gt.reversal.visibility'
    _description = 'Generated Reversal Evidence'
    _check_company_auto = True

    plan_id = fields.Many2one('gt.transfer.reversal.plan', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='plan_id.company_id', store=True, index=True)
    source_move_id = fields.Many2one('stock.move', check_company=True, ondelete='set null')
    product_id = fields.Many2one('product.product', check_company=True)
    uom_id = fields.Many2one('uom.uom')
    lot_id = fields.Many2one('stock.lot', check_company=True)
    owner_id = fields.Many2one('res.partner')
    source_location_id = fields.Many2one('stock.location', check_company=True)
    destination_location_id = fields.Many2one('stock.location', check_company=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(self.env._("Only the analysis can generate rows."))

    def write(self, vals):
        raise AccessError(self.env._("Analysis rows cannot be edited."))

    def unlink(self):
        raise AccessError(self.env._("Analysis rows cannot be deleted."))

    def _generate(self, values):
        return super().create(values)

    def _discard(self):
        return super().unlink()


class Line(models.Model):
    _name = 'gt.transfer.reversal.plan.line'
    _inherit = 'gt.reversal.snapshot'
    _description = 'Reversal Quantity Analysis'
    _rec_name = 'product_id'

    source_move_line_id = fields.Many2one('stock.move.line', check_company=True)
    serial_location_id = fields.Many2one('stock.location', check_company=True)
    completed_qty = fields.Float(digits='Product Unit')
    previously_returned_qty = fields.Float(digits='Product Unit')
    pending_return_qty = fields.Float(digits='Product Unit')
    physical_remaining_qty = fields.Float(compute='_compute_remaining', digits='Product Unit')
    remaining_return_qty = fields.Float(string='Uncommitted', digits='Product Unit')

    @api.depends('completed_qty', 'previously_returned_qty')
    def _compute_remaining(self):
        for line in self:
            line.physical_remaining_qty = max(0, line.completed_qty - line.previously_returned_qty)

    linked_downstream_qty = fields.Float(digits='Product Unit')
    candidate_qty = fields.Float(digits='Product Unit')
    blocked_qty = fields.Float(digits='Product Unit')
    review_qty = fields.Float(digits='Product Unit')
    available_qty_snapshot = fields.Float(digits='Product Unit')
    reserved_qty_snapshot = fields.Float(digits='Product Unit')
    analysis_status = fields.Selection(RESULTS)
    explanation = fields.Text()
    related_move_ids = fields.Many2many('stock.move', check_company=True)
    possible_move_ids = fields.Many2many('stock.move', 'gt_possible_move_rel', check_company=True)

    def action_related_transfers(self):
        self.ensure_one()
        self.check_access('read')
        moves = self.env['stock.move'].search([
            ('id', 'in', (self.related_move_ids | self.possible_move_ids).ids),
            ('company_id', '=', self.company_id.id)])
        transfers = self.env['stock.picking'].search([
            ('id', 'in', moves.picking_id.ids), ('company_id', '=', self.company_id.id)])
        if not transfers:
            raise UserError(self.env._("No accessible transfer for this evidence."))
        return dict(type='ir.actions.act_window', name=self.env._("Linked and possible transfers"),
                    res_model='stock.picking', views=[(False, 'list'), (False, 'form')],
                    domain=[('id', 'in', transfers.ids)])


class Step(models.Model):
    _name = 'gt.transfer.reversal.step'
    _inherit = 'gt.reversal.snapshot'
    _description = 'Proposed Reversal Step'
    _order = 'sequence, id'
    _rec_name = 'sequence'

    sequence = fields.Integer()
    related_picking_id = fields.Many2one('stock.picking', check_company=True)
    prerequisite_id = fields.Many2one('gt.transfer.reversal.step', check_company=True)
    proposed_qty = fields.Float(digits='Product Unit')
    step_status = fields.Selection([('candidate', 'Candidate'), ('conditional', 'Conditional'),
                                    ('blocked', 'Blocked'), ('manual_review', 'Manual review')])
    instruction = fields.Text()


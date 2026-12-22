from odoo import Command
from odoo.tests import TransactionCase, new_test_user


class PlannerCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        quiet = dict(no_reset_password=True, mail_create_nosubscribe=True)
        cls.manager = new_test_user(cls.env, login='planner.manager', groups='stock.group_stock_manager', context=quiet)
        cls.reader = new_test_user(cls.env, login='planner.reader', groups='stock.group_stock_user', context=quiet)
        cls.Plan = cls.env['gt.transfer.reversal.plan'].with_user(cls.manager)
        cls.other = cls.env['res.company'].create({'name': 'Other logistics'})
        wh = cls.env['stock.warehouse']
        cls.wa = wh.search([('company_id', '=', cls.env.company.id)], limit=1)
        cls.wb = wh.create({'name': 'Warehouse B', 'code': 'GTB'})
        cls.a, cls.b = cls.wa.lot_stock_id, cls.wb.lot_stock_id
        cls.c = cls.env['stock.location'].create({'name': 'Stage C', 'location_id': cls.b.id})
        cls.vendor = cls.env.ref('stock.stock_location_suppliers')
        cls.customer = cls.env.ref('stock.stock_location_customers')
        cls.product, cls.batch, cls.serial = cls.env['product.product'].create([
            dict(name='Reversal ' + tracking, tracking=tracking if tracking != 'none' else False, is_storable=True)
            for tracking in ('none', 'lot', 'serial')])
        cls.lot, cls.sn = cls.env['stock.lot'].create([
            dict(name=p.name, product_id=p.id, company_id=cls.env.company.id)
            for p in (cls.batch, cls.serial)])
        cls.receipt = cls.transfer(cls.vendor, cls.a, 60)
        cls.original = cls.transfer(cls.a, cls.b, 10)

    @classmethod
    def transfer(cls, src, dest, qty, *, origins=None, lot=None, done=True, unit=None, split=False):
        product = lot.product_id if lot else cls.product
        unit = unit or product.uom_id
        kind = (cls.wa.in_type_id if src == cls.vendor else
                cls.wb.out_type_id if dest == cls.customer else cls.wa.int_type_id)
        route = dict(location_id=src.id, location_dest_id=dest.id)
        picking = cls.env['stock.picking'].create(dict(route, picking_type_id=kind.id))
        move = cls.env['stock.move'].create(dict(
            route, product_id=product.id, product_uom_qty=qty, uom_id=unit.id,
            picking_id=picking.id, move_orig_ids=[Command.set(origins.ids if origins else [])]))
        picking.action_confirm()
        if done:
            if lot or split:
                move.move_line_ids.unlink()
                parts = [qty / 2] * 2 if split else [qty]
                cls.env['stock.move.line'].create([
                    dict(route, move_id=move.id, picking_id=picking.id, product_id=product.id,
                         uom_id=unit.id, quantity=q, lot_id=lot.id if lot else False)
                    for q in parts])
            else:
                move.quantity = qty
            move.picked = True
            picking.button_validate()
            assert picking.state == 'done', picking.state
        return picking

    def returned(self, qty, picking=None, done=True):
        result = (picking or self.original)._create_return()
        result.move_ids.product_uom_qty = qty
        result.action_confirm()
        if done:
            result.move_ids.quantity = qty
            result.move_ids.picked = True
            result.button_validate()
            self.assertEqual(result.state, 'done')
        return result

    def plan(self, picking=None):
        plan = self.Plan.create(dict(picking_id=(picking or self.original).id, reason='Wrong destination'))
        for row in plan.line_ids:
            self.assertEqual(row.uom_id.compare(row.completed_qty,
                row.previously_returned_qty + row.pending_return_qty + row.candidate_qty
                + row.blocked_qty + row.review_qty), 0)
            self.assertGreaterEqual(min(row.candidate_qty, row.review_qty, row.blocked_qty), 0)
        return plan

    def downstream(self, qty=2, dest=None, done=True):
        return self.transfer(self.b, dest or self.customer, qty, origins=self.original.move_ids, done=done)


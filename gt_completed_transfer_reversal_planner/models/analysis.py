"""Read-only analysis. All proposed quantities use the product's base unit."""
from collections import Counter

from odoo import Command
from odoo.exceptions import AccessError, UserError


class Uncertain(Exception):
    """Stop allocation for this origin without discarding other origins."""


class Analysis:
    MAX_NODES = 1600
    MAX_DEPTH = 12

    def __init__(self, picking):
        self.picking = picking
        self.env = picking.env
        self.company = picking.company_id
        self.budget = {}
        self.snapshots = {}
        self.steps = []
        self.evidence = {}

    @staticmethod
    def status(rows):
        kinds = [key for key in ('candidate', 'blocked', 'review')
                 if any(row[key + '_qty'] for row in rows)]
        if len(kinds) > 1:
            return 'partial'
        if 'review' in kinds:
            return 'manual_review'
        return kinds[0] if kinds else 'no_action'

    def _load_graph(self, roots):
        # Fetch each frontier together. Compare visible links with database counts
        # so a record rule cannot silently turn a hidden dependency into a leaf.
        Move = self.env['stock.move']
        Move.flush_model(['move_dest_ids', 'origin_returned_move_id'])
        self.env['stock.move.line'].flush_model(['move_id'])
        seen = set()
        frontier = roots
        for depth in range(self.MAX_DEPTH + 1):
            if not frontier:
                return
            seen.update(frontier.ids)
            if len(seen) > self.MAX_NODES:
                break
            frontier.check_access('read')
            if frontier.company_id != self.company:
                raise Uncertain("Incomplete analysis. Verify company boundaries.")
            self.env.cr.execute("""
                SELECT (SELECT count(*) FROM stock_move_move_rel WHERE move_orig_id IN %s),
                       (SELECT count(*) FROM stock_move WHERE origin_returned_move_id IN %s),
                       (SELECT count(*) FROM stock_move_move_rel WHERE move_dest_id IN %s),
                       (SELECT count(*) FROM stock_move_line WHERE move_id IN %s)
            """, [tuple(frontier.ids)] * 4)
            counts = self.env.cr.fetchone()
            if max(counts) > self.MAX_NODES * 2 or counts != tuple(
                    sum(len(m[f]) for m in frontier)
                    for f in ('move_dest_ids', 'returned_move_ids', 'move_orig_ids', 'move_line_ids')):
                raise Uncertain("Incomplete movement links or traversal limit reached.")
            children = frontier.move_dest_ids | frontier.returned_move_ids
            children.check_access('read')
            if children and children.company_id != self.company:
                raise Uncertain("Incomplete analysis. Verify company boundaries.")
            frontier.move_line_ids.fetch(['quantity', 'lot_id', 'uom_id'])
            frontier = children.filtered(lambda m: m.id not in seen and m.state != 'cancel')
        if frontier:
            raise Uncertain("Incomplete analysis. Movement depth or size limit reached.")

    def run(self):
        moves = self.picking.move_ids.filtered(lambda m: m.state == 'done')
        self.env['stock.move'].flush_model(['picking_id', 'state'])
        self.env.cr.execute("SELECT count(*) FROM stock_move WHERE picking_id = %s AND state = 'done'",
                            [self.picking.id])
        if self.env.cr.fetchone()[0] != len(moves):
            raise UserError(self.env._("Incomplete analysis. Check access to completed movements."))
        if len(moves) > self.MAX_NODES or len(moves.move_line_ids) > self.MAX_NODES * 2:
            raise UserError(self.env._("Incomplete analysis. Too many original movements or details."))
        origins = moves.move_line_ids.filtered(lambda line: line.quantity > 0).sorted('id')
        if any(line.quantity < 0 for line in moves.move_line_ids):
            raise UserError(self.env._("Negative completed details require manual reconciliation."))
        if not origins:
            raise UserError(self.env._("No completed quantities to analyze."))
        warning = ''
        try:
            self._load_graph(moves)
        except AccessError:
            warning = 'Incomplete analysis. Check movement access.'
        except Uncertain as exc:
            warning = str(exc)
        self.keys = Counter(self._key(line) for line in origins)
        self.serials = Counter(line.lot_id.id for line in origins if line.product_id.tracking == 'serial')
        rows = [self._origin(line, warning) for line in origins]
        summary = ("Historical snapshot. Plans may overlap and never reserve stock. Recheck quantities and physical "
                   "custody before using standard returns. Untracked or shared lots may be "
                   "commingled. Missing links cannot establish provenance. Review valuation "
                   "and billing separately.")
        return rows, self.steps, (warning + ' ' + summary).strip()

    @staticmethod
    def _key(line):
        return line.move_id.id, line.lot_id.id, line.owner_id.id, line.location_dest_id.id

    def _qty(self, line):
        raw = line.uom_id._compute_quantity(line.quantity, self.unit, round=False)
        qty = self.unit.round(raw, rounding_method='HALF-UP')
        if raw < 0 or abs(raw - qty) > 1e-8:
            raise UserError(self.env._("Cannot reconcile a movement at the product unit precision."))
        return qty

    def _origin(self, line, warning):
        self.product = line.product_id
        self.unit = self.product.uom_id
        self.lot = line.lot_id
        self.visited = set()
        self.exchange = False
        self.related = set()
        self.possible = set()
        self.notes = []
        self.base = dict(product_id=self.product.id, lot_id=self.lot.id,
                         owner_id=line.owner_id.id, uom_id=self.unit.id)
        qty = self._qty(line)
        self.row = dict(self.base, source_move_line_id=line.id, source_move_id=line.move_id.id,
                        source_location_id=line.location_id.id, destination_location_id=line.location_dest_id.id,
                        completed_qty=qty, previously_returned_qty=0, pending_return_qty=0,
                        remaining_return_qty=qty, linked_downstream_qty=0, candidate_qty=0,
                        review_qty=0, blocked_qty=0)
        saved = self.budget.copy()
        start = len(self.steps)
        try:
            if warning:
                raise Uncertain(warning)
            if not qty:
                raise Uncertain("Zero quantity after conversion. Check product precision.")
            if self.product.tracking and not self.lot:
                raise Uncertain("Missing lot or serial.")
            if self.product.tracking == 'serial' and (qty != 1 or self.serials[self.lot.id] != 1):
                raise Uncertain("Duplicate or non-unit serial.")
            if self.product.tracking == 'serial':
                positions = self.env['stock.quant'].search([
                    ('company_id', '=', self.company.id), ('lot_id', '=', self.lot.id),
                    ('product_id', '=', self.product.id), ('location_id.usage', '=', 'internal'),
                    ('quantity', '>', 0)], limit=2)
                if len(positions) > 1 or (positions and positions.quantity != 1):
                    raise Uncertain("Conflicting serial positions. Verify physical custody.")
                self.row['serial_location_id'] = positions.location_id.id
            if self.keys[self._key(line)] > 1 and (line.move_id.move_dest_ids or line.move_id.returned_move_ids):
                raise Uncertain("Several source lines share movement links. Verify attribution.")
            self._walk(line, qty, [])
        except (AccessError, Uncertain) as exc:
            # A failed branch may have populated new snapshots. Restore
            # their full balances too, so later origins can safely use them.
            self.budget = {key: saved.get(key, values[0]) for key, values in self.snapshots.items()}
            del self.steps[start:]
            reason = str(exc) if isinstance(exc, Uncertain) else 'Incomplete analysis. Verify stock access.'
            self.notes.clear()
            self.row.update(candidate_qty=0, blocked_qty=0, review_qty=0)
            self.notes.append(reason)
            self.row.update(linked_downstream_qty=0)
            self._propose(line, self.row['remaining_return_qty'], 'manual_review', reason, [])
        self.row.update(analysis_status=self.status([self.row]),
                        related_move_ids=[Command.set(sorted(self.related))],
                        possible_move_ids=[Command.set(sorted(self.possible))],
                        explanation=' '.join(dict.fromkeys(self.notes)) or 'Already returned or committed.')
        return self.row

    def _stock(self, line):
        loc = line.location_dest_id
        key = (self.product.id, loc.id, self.lot.id, line.owner_id.id, line.result_package_id.id)
        if key not in self.snapshots:
            quants = self.env['stock.quant']._gather(
                self.product, loc, lot_id=self.lot, package_id=line.result_package_id,
                owner_id=line.owner_id, strict=True).filtered(
                    lambda q: q.lot_id == self.lot and q.company_id == self.company)
            if any(q.quantity < 0 or q.reserved_quantity < 0 or q.reserved_quantity > q.quantity for q in quants):
                raise Uncertain("Inconsistent stock or reservations. Verify the location balance.")
            free = max(0, self.unit.round(sum(quants.mapped('available_quantity')), rounding_method='DOWN'))
            self.snapshots[key] = free, max(0, sum(quants.mapped('reserved_quantity')))
            self.budget[key] = free
        return key

    def _matching(self, move, line, returning):
        if move.product_id != self.product or move.company_id != self.company:
            raise Uncertain("Product or company mismatch.")
        details = move.move_line_ids
        if move.state != 'done':
            demand = move.uom_id._compute_quantity(move.product_uom_qty, self.unit)
            if returning and move.location_dest_id != line.location_id:
                raise Uncertain("Pending return destination differs from the original.")
            assigned = sum(self._qty(d) for d in details)
            if not max(demand, assigned):
                raise Uncertain("Pending movement has no confirmed quantity.")
            if self.lot and self.unit.compare(assigned, demand) < 0:
                raise Uncertain("Pending movement has unassigned lots.")
            if not self.lot:
                if move.location_id != line.location_dest_id or move.restrict_partner_id or any(
                        d.owner_id or d.package_id or d.location_id != line.location_dest_id for d in details):
                    raise Uncertain("Pending source, package or ownership is ambiguous.")
                return [(move, max(demand, assigned))]
        if not details:
            raise Uncertain("Missing movement details.")
        result = []
        for d in details.sorted('id'):
            if d.lot_id != self.lot:
                if not d.lot_id:
                    raise Uncertain("Missing downstream lot.")
                continue
            if d.location_id != line.location_dest_id or d.owner_id or d.package_id or d.result_package_id:
                raise Uncertain("Location, package or ownership changed.")
            if returning and d.location_dest_id != line.location_id:
                raise Uncertain("Return route differs from the original.")
            result.append((d, self._qty(d)))
        return result

    def _evidence(self, line, excluded):
        # Include same-second events, since stock timestamps may lack microseconds.
        key = (self.product.id, line.location_dest_id.id, self.lot.id, line.owner_id.id, line.date)
        if key not in self.evidence:
            domain = [('company_id', '=', self.company.id), ('product_id', '=', self.product.id),
                      ('location_id', '=', line.location_dest_id.id), ('lot_id', '=', self.lot.id),
                      ('owner_id', '=', line.owner_id.id), ('state', '=', 'done'), ('date', '>=', line.date)]
            evidence = self.env['stock.move.line'].search(domain, order='id', limit=self.MAX_NODES + 1)
            if len(evidence) > self.MAX_NODES:
                raise Uncertain("Possible movement evidence exceeds the analysis limit.")
            amounts = Counter()
            for detail in evidence:
                amounts[detail.move_id.id] += self._qty(detail)
            self.evidence[key] = amounts
        amounts = self.evidence[key]
        possible = amounts.keys() - excluded
        self.possible.update(possible)
        return sum(amounts[move_id] for move_id in sorted(possible))

    def _net_return(self, move, parent, depth=1):
        """Only explicit return edges alternate direction. Never net pending exchanges."""
        if depth > self.MAX_DEPTH or move.id in self.visited:
            raise Uncertain("Cycle or repeated return. Verify the chain.")
        self.visited.add(move.id)
        self.related.add(move.id)
        matches = self._matching(move, parent, True)
        amount = sum(q for _, q in matches)
        children = move.returned_move_ids.filtered(lambda m: m.state != 'cancel').sorted('id')
        if any(m.state != 'cancel' and not m.origin_returned_move_id for m in move.move_dest_ids):
            raise Uncertain("Additional dependencies on returned stock. Verify its destination.")
        if children:
            self.exchange = True
            if move.state != 'done' or len(matches) != 1:
                raise Uncertain("Ambiguous split or pending return chain.")
            for child in children:
                if child.state != 'done':
                    raise Uncertain("Pending exchange. Reconcile the return chain manually.")
                amount -= self._net_return(child, matches[0][0], depth + 1)
        if self.unit.compare(amount, 0) < 0:
            raise Uncertain("Return chain exceeds the preceding quantity.")
        return max(0, self.unit.round(amount))

    def _walk(self, line, qty, path):
        move = line.move_id
        if move.id in self.visited or len(path) > self.MAX_DEPTH:
            raise Uncertain("Cycle or repeated movement. Verify the chain.")
        self.visited.add(move.id)
        src, dest = line.location_id, line.location_dest_id
        if any(loc.usage == 'internal' and loc.company_id != self.company for loc in (src, dest)):
            raise Uncertain("Verify ownership of shared or intercompany locations.")
        if (move.is_scrap or not self.product.is_storable or line.owner_id or line.package_id or line.result_package_id
                or not move.picking_id or src == dest or (src.usage, dest.usage) not in
                {('supplier', 'internal'), ('internal', 'internal'), ('internal', 'customer')}):
            raise Uncertain("Check unsupported route, scrap, production, package, ownership or product type.")
        if dest.usage == 'internal':
            key = self._stock(line)
            if not path:
                self.row['available_qty_snapshot'], self.row['reserved_qty_snapshot'] = self.snapshots[key]
        links = (move.move_dest_ids | move.returned_move_ids).filtered(
            lambda m: m.state != 'cancel').sorted('id')
        self.related.update(links.ids)
        if any(child.id in self.visited for child in links):
            raise Uncertain("Cycle or repeated movement in linked operations.")
        returned = pending = 0
        downstream = []
        for child in links:
            if child.origin_returned_move_id == move:
                amount = self._net_return(child, line)
                if child.state == 'done':
                    returned += amount
                else:
                    pending += amount
            else:
                downstream.append(child)
        remaining = self.unit.round(qty - returned - pending)
        if remaining < 0:
            raise Uncertain("Return quantities exceed the attributed amount.")
        if not path:
            self.row.update(previously_returned_qty=returned, pending_return_qty=pending,
                            remaining_return_qty=remaining)
        if self.exchange:
            raise Uncertain("Net returns include an exchange. Verify physical custody before proceeding.")
        if pending:
            self.notes.append("Pending return already committed. Verify its reservation.")
        if not remaining:
            return returned, pending
        if dest.usage == 'customer':
            self._propose(line, remaining, 'manual_review',
                          'Verify physical customer return or legitimate business correction.', path)
            return returned, pending

        local = remaining
        branches = []
        for child in downstream:
            if child.origin_returned_move_id or child.move_orig_ids != move:
                raise Uncertain("Merged or conflicting origins. Verify allocation.")
            for detail, amount in self._matching(child, line, False):
                if not amount:
                    continue
                local = self.unit.round(local - amount)
                if child.state == 'done':
                    branches.append((detail, amount))
                    if not path:
                        self.row['linked_downstream_qty'] += amount
                else:
                    self._propose(line, amount, 'blocked', 'Resolve pending downstream transfer.', path)
        # Reconcile completed child returns before allocating the local balance.
        offset = len(self.steps)
        for detail, amount in branches:
            restored, committed = self._walk(detail, amount, [line] + path)
            local = self.unit.round(local + restored)
            if committed:
                self._propose(line, committed, 'blocked', 'Wait for pending downstream return.', path)
        branch_steps = self.steps[offset:]
        del self.steps[offset:]
        if local < 0:
            raise Uncertain("Linked quantities exceed the remaining stock.")
        possible = self._evidence(line, set(links.ids) | self.visited) if local else 0
        if possible:
            self.notes.append("Possible independent movement. Attribution is unconfirmed.")
        uncertain = min(local, possible)
        eligible = self.unit.round(local - uncertain)
        free = min(eligible, self.budget[key])
        self.budget[key] = self.unit.round(self.budget[key] - free)
        if self.product.tracking == 'serial' and free not in (0, 1):
            raise Uncertain("Verify fractional serial balance.")
        instruction = ('Use the standard vendor return. Review billing separately.'
                       if src.usage == 'supplier' else 'Recheck stock and use the standard transfer return.')
        self._propose(line, free, 'candidate', instruction, path)
        self._propose(line, self.unit.round(eligible - free), 'blocked',
                      'Insufficient free stock at this location. Check reservations.', path)
        self._propose(line, uncertain, 'manual_review', 'Verify possible unlinked movement.', path)
        shift = len(self.steps) - offset
        for step in branch_steps:
            if step.get('requires'):
                step['requires'] += shift
            self.steps.append(step)
        return returned, pending

    def _propose(self, line, qty, status, message, path):
        if qty < 0:
            raise Uncertain('Inconsistent movement quantity.')
        if not qty:
            return
        self.notes.append(message)
        bucket = 'review' if status == 'manual_review' else ('blocked' if path else status)
        field = bucket + '_qty'
        self.row[field] = self.unit.round(self.row[field] + qty)
        if path:
            self.notes.append("Upstream return depends on physical completion of earlier steps.")
        for index, detail in enumerate([line] + path):
            self.steps.append(dict(
                self.base, source_move_id=detail.move_id.id, related_picking_id=detail.picking_id.id,
                source_location_id=detail.location_dest_id.id, destination_location_id=detail.location_id.id,
                proposed_qty=qty, step_status='conditional' if index else status,
                requires=len(self.steps) if index else None,
                instruction='Only after prerequisite completion and stock verification.' if index else message))


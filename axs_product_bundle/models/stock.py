import odoo
from odoo import api, fields, models

# Odoo 19 moved the procurement run from procurement.group to stock.rule
PROCUREMENT_MODEL = 'procurement.group' if odoo.release.version_info[0] < 19 else 'stock.rule'


class AxsBundleProcurement(models.Model):
    _inherit = PROCUREMENT_MODEL

    @api.model
    def run(self, procurements, raise_user_error=True):
        """A procurement for a bundle becomes one procurement per component."""
        Procurement = self.env[PROCUREMENT_MODEL].Procurement
        result = []
        for procurement in procurements:
            # positional: the unit field is product_uom before Odoo 20 and uom_id since
            product, product_qty, product_uom, location, name, origin, company, values = procurement
            if not product.axs_is_bundle:
                result.append(procurement)
                continue
            bundle_qty = product_uom._compute_quantity(product_qty, product.uom_id, round=False)
            for line in product.product_tmpl_id.axs_bundle_line_ids:
                component = line.product_id
                qty, uom = component.uom_id._adjust_uom_quantities(bundle_qty * line.quantity, component.uom_id)
                result.append(Procurement(component, qty, uom, location, name, origin, company, dict(values)))
        return super().run(result, raise_user_error=raise_user_error)


class StockMove(models.Model):
    _inherit = 'stock.move'

    axs_bundle_id = fields.Many2one('product.product', string='Bundle', compute='_compute_axs_bundle_id', store=True,
                                    index=True, help='Bundle sold on the order line this component belongs to.')

    @api.depends('sale_line_id.product_id', 'product_id')
    def _compute_axs_bundle_id(self):
        for move in self:
            bundle = move.sale_line_id.product_id
            move.axs_bundle_id = bundle if bundle.axs_is_bundle and bundle != move.product_id else False

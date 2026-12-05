"""A material rate of 0 on a quotation item is accepted; only an empty one counts as missing."""
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from quotation.models import Quotation
from quotation.serializers import QuotationItemSerializer


class ZeroMaterialRateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('zeroquoter', 'z@example.com', 'x')

    def data(self, **changes):
        data = {'jobname': 'ZEROTEST', 'dimension': '100x100', 'supply': 'Pouch', 'structure': 'PET/PE',
                'cyl_rate': '8000', 'no_of_cyl': 2, 'material_rate': '0', 'pouch_per_kg': None,
                'per_pouch_cost': None, 'moq': 100, 'unit': 'Kg'}
        data.update(changes)
        return data

    def save(self, **changes):
        serializer = QuotationItemSerializer(data=self.data(**changes))
        self.assertTrue(serializer.is_valid(), serializer.errors)
        quote = Quotation.objects.create(partyname='ZEROTEST', add='x', contact='1', createdby=self.user)
        return serializer.save(quote=quote)

    def test_zero_is_accepted_per_kg_and_costs_nothing_for_material(self):
        item = self.save()
        self.assertEqual(item.material_rate, Decimal('0'))
        self.assertEqual(item.itemtotalcost, 0)
        self.assertEqual(item.item_cylinder_cost, Decimal('16000'))          # the cylinders still count

    def test_zero_is_accepted_per_pouch_without_a_pouch_cost(self):
        self.assertEqual(self.save(unit='Nos.').itemtotalcost, 0)

    def test_a_typed_pouch_cost_is_never_replaced_because_the_rate_is_zero(self):
        item = self.save(unit='Nos.', per_pouch_cost='5.24', pouch_per_kg=37)
        self.assertEqual(item.per_pouch_cost, Decimal('5.24'))
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.per_pouch_cost, Decimal('5.24'))
        self.assertEqual(item.itemtotalcost, Decimal('524.00'))

    def test_an_empty_rate_is_still_missing(self):
        serializer = QuotationItemSerializer(data=self.data(material_rate=None))
        self.assertFalse(serializer.is_valid())
        self.assertEqual(sorted(serializer.errors), ['per_pouch_cost', 'unit'])

    def test_an_ordinary_rate_still_works_out_the_pouch_cost(self):
        item = self.save(material_rate='370', pouch_per_kg=37)
        self.assertEqual(item.per_pouch_cost, Decimal('10.00'))

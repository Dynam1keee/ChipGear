from django.db import IntegrityError, transaction
from django.test import TestCase

from carts.models import Cart
from goods.models import Category, Product
from users.models import User


class CartDatabaseConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        category = Category.objects.create(
            name='Processors', slug='processors', model_name='CPU'
        )
        cls.product = Product.objects.create(
            name='Test CPU', slug='test-cpu', manufacturer='Acme',
            price=100, quantity=5, category=category,
        )
        cls.alice = User.objects.create_user(username='alice', password='pass12345')
        cls.bob = User.objects.create_user(username='bob', password='pass12345')

    def assert_integrity_error(self, **values):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Cart.objects.create(product=self.product, **values)

    def test_quantity_must_be_positive(self):
        self.assert_integrity_error(user=self.alice, quantity=0)

    def test_cart_must_have_exactly_one_owner(self):
        self.assert_integrity_error(quantity=1)
        self.assert_integrity_error(
            user=self.alice, session_key='guest-session', quantity=1
        )
        self.assert_integrity_error(
            session_key='', quantity=1
        )

    def test_user_cannot_have_duplicate_product_lines(self):
        Cart.objects.create(user=self.alice, product=self.product, quantity=1)
        self.assert_integrity_error(user=self.alice, quantity=1)

    def test_guest_session_cannot_have_duplicate_product_lines(self):
        Cart.objects.create(
            session_key='guest-session', product=self.product, quantity=1
        )
        self.assert_integrity_error(session_key='guest-session', quantity=1)

    def test_different_owners_can_have_the_same_product(self):
        Cart.objects.create(user=self.alice, product=self.product, quantity=1)
        Cart.objects.create(user=self.bob, product=self.product, quantity=1)
        Cart.objects.create(session_key='guest-session', product=self.product, quantity=1)
        self.assertEqual(Cart.objects.count(), 3)

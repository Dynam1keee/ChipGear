import json

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from carts.models import Cart
from goods.models import Category, Product
from users.models import User

STRONG_PASSWORD = 'Xk9!mQ2#rTz'


@override_settings(
    CACHES={
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
    },
    REST_FRAMEWORK={
        **settings.REST_FRAMEWORK,
        'DEFAULT_THROTTLE_RATES': {'auth_login': '100/min', 'auth_register': '100/min'},
    },
)
class AuthApiTestCase(TestCase):
    def setUp(self):
        cache.clear()

    @classmethod
    def setUpTestData(cls):
        category = Category.objects.create(name='Processors', slug='processors', model_name='CPU')
        cls.cpu = Product.objects.create(
            name='Test CPU', slug='test-cpu', manufacturer='Acme',
            price=100, discount=10, quantity=5, category=category,
        )
        cls.mouse = Product.objects.create(
            name='Test Mouse', slug='test-mouse', manufacturer='Acme',
            price=20, discount=0, quantity=3, category=category,
        )
        cls.alice = User.objects.create_user(
            username='alice', password='pass12345', first_name='Alice', email='alice@example.com'
        )

    def post_json(self, name, data, client=None, **extra):
        return (client or self.client).post(
            reverse(name), data=json.dumps(data), content_type='application/json', **extra
        )

    def login(self, client=None, password='pass12345'):
        return self.post_json('api:login', {'username': 'alice', 'password': password}, client)

    def me(self, client=None):
        return (client or self.client).get(reverse('api:me')).json()['user']

    def registration_data(self, **changes):
        data = {
            'first_name': 'Charlie', 'last_name': 'Brown', 'username': 'charlie',
            'email': 'charlie@example.com',
            'password1': STRONG_PASSWORD, 'password2': STRONG_PASSWORD,
        }
        data.update(changes)
        return data


class PasswordWidgetTests(AuthApiTestCase):
    def test_password_fields_use_password_widgets(self):
        from django.forms import PasswordInput
        from users.forms import UserLoginForm, UserRegistrationForm

        self.assertIsInstance(UserLoginForm().fields['password'].widget, PasswordInput)
        registration = UserRegistrationForm()
        self.assertIsInstance(registration.fields['password1'].widget, PasswordInput)
        self.assertIsInstance(registration.fields['password2'].widget, PasswordInput)


class MeAndCsrfTests(AuthApiTestCase):
    def test_guest_has_no_user(self):
        response = self.client.get(reverse('api:me'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'user': None})

    def test_logged_in_user_data(self):
        self.client.force_login(self.alice)

        self.assertEqual(
            self.me(),
            {'id': self.alice.id, 'username': 'alice', 'first_name': 'Alice',
             'last_name': '', 'email': 'alice@example.com', 'is_staff': False},
        )

    def test_me_tells_if_the_user_is_staff(self):
        self.alice.is_staff = True
        self.alice.save()
        self.client.force_login(self.alice)
        self.assertTrue(self.me()['is_staff'])

    def test_csrf_endpoint_sets_the_cookie(self):
        response = self.client.get(reverse('api:csrf'))

        self.assertEqual(response.status_code, 200)
        self.assertIn('csrftoken', response.cookies)


class LoginTests(AuthApiTestCase):
    def test_login(self):
        response = self.login()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['user']['username'], 'alice')
        self.assertNotIn('password', response.json()['user'])
        self.assertEqual(self.me()['username'], 'alice')  # the session works

    def test_wrong_password(self):
        response = self.login(password='wrong')

        self.assertEqual(response.status_code, 400)
        self.assertIn('non_field_errors', response.json())
        self.assertIsNone(self.me())

    def test_missing_fields(self):
        response = self.post_json('api:login', {})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()), {'username', 'password'})

    def test_inactive_user_cannot_log_in(self):
        User.objects.filter(username='alice').update(is_active=False)

        self.assertEqual(self.login().status_code, 400)
        self.assertIsNone(self.me())

    def test_logout(self):
        self.login()

        response = self.client.post(reverse('api:logout'))

        self.assertEqual(response.status_code, 204)
        self.assertIsNone(self.me())

    def test_logout_of_a_guest_is_harmless(self):
        self.assertEqual(self.client.post(reverse('api:logout')).status_code, 204)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(reverse('api:login')).status_code, 405)


@override_settings(
    REST_FRAMEWORK={
        **settings.REST_FRAMEWORK,
        'DEFAULT_THROTTLE_RATES': {'auth_login': '5/min', 'auth_register': '3/hour'},
    },
)
class AuthenticationThrottleTests(AuthApiTestCase):

    def test_login_is_limited_to_five_attempts_per_minute(self):
        for _ in range(5):
            self.assertEqual(self.login(password='wrong').status_code, 400)

        self.assertEqual(self.login(password='wrong').status_code, 429)

    def test_registration_is_limited_to_three_attempts_per_hour(self):
        for _ in range(3):
            response = self.post_json('api:register', {})
            self.assertEqual(response.status_code, 400)

        self.assertEqual(self.post_json('api:register', {}).status_code, 429)

    def test_client_cannot_bypass_login_limit_by_spoofing_forwarded_ip(self):
        for index in range(5):
            response = self.post_json(
                'api:login', {'username': 'alice', 'password': 'wrong'},
                HTTP_X_FORWARDED_FOR=f'198.51.100.{index + 1}, 203.0.113.10',
            )
            self.assertEqual(response.status_code, 400)

        response = self.post_json(
            'api:login', {'username': 'alice', 'password': 'wrong'},
            HTTP_X_FORWARDED_FOR='192.0.2.55, 203.0.113.10',
        )
        self.assertEqual(response.status_code, 429)


class CartMergeTests(AuthApiTestCase):
    def add(self, product):
        return self.client.post(reverse('api:cart_items'), {'product_id': product.id})

    def test_guest_cart_moves_to_the_user_on_login(self):
        self.add(self.cpu)
        self.add(self.cpu)

        self.login()

        item = Cart.objects.get()
        self.assertEqual(item.user, self.alice)
        self.assertEqual(item.quantity, 2)
        cart = self.client.get(reverse('api:cart')).json()
        self.assertEqual(cart['total_quantity'], 2)

    def test_same_product_quantities_are_added(self):
        Cart.objects.create(user=self.alice, product=self.cpu, quantity=2)
        self.add(self.cpu)
        self.add(self.cpu)

        self.login()

        self.assertEqual(Cart.objects.get().quantity, 4)  # 2 + 2

    def test_merged_quantity_does_not_exceed_the_stock(self):
        Cart.objects.create(user=self.alice, product=self.cpu, quantity=4)
        self.add(self.cpu)
        self.add(self.cpu)

        self.login()

        self.assertEqual(Cart.objects.get().quantity, 5)  # 4 + 2 is more than 5 in stock

    def test_users_own_quantity_is_reduced_to_the_stock(self):
        Cart.objects.create(user=self.alice, product=self.cpu, quantity=4)
        self.add(self.cpu)
        Product.objects.filter(pk=self.cpu.pk).update(quantity=2)  # less than the user already has

        self.login()

        item = Cart.objects.get()
        self.assertEqual(item.user, self.alice)
        self.assertEqual(item.quantity, 2)

    def test_users_item_out_of_stock_is_removed(self):
        Cart.objects.create(user=self.alice, product=self.cpu, quantity=4)
        Cart.objects.create(user=self.alice, product=self.mouse, quantity=1)
        self.add(self.cpu)
        Product.objects.filter(pk=self.cpu.pk).update(quantity=0)

        self.login()

        item = Cart.objects.get()  # only the other product is left
        self.assertEqual((item.user, item.product, item.quantity), (self.alice, self.mouse, 1))

    def test_quantity_is_reduced_to_the_stock_on_login(self):
        for _ in range(3):
            self.add(self.cpu)
        Product.objects.filter(pk=self.cpu.pk).update(quantity=2)  # sold in the meantime

        self.login()

        item = Cart.objects.get()
        self.assertEqual(item.user, self.alice)
        self.assertEqual(item.quantity, 2)

    def test_item_out_of_stock_is_removed_on_login(self):
        self.add(self.cpu)
        Product.objects.filter(pk=self.cpu.pk).update(quantity=0)

        self.login()

        self.assertFalse(Cart.objects.exists())

    def test_different_products_are_both_kept(self):
        Cart.objects.create(user=self.alice, product=self.cpu, quantity=1)
        self.add(self.mouse)

        self.login()

        products = sorted(Cart.objects.values_list('product__slug', flat=True))
        self.assertEqual(products, ['test-cpu', 'test-mouse'])
        self.assertEqual(Cart.objects.filter(user=self.alice).count(), 2)

    def test_other_guests_carts_are_not_touched(self):
        other_guest = Client()
        other_guest.post(reverse('api:cart_items'), {'product_id': self.mouse.id})
        self.add(self.cpu)

        self.login()

        self.assertIsNone(Cart.objects.get(product=self.mouse).user)
        self.assertEqual(Cart.objects.get(product=self.cpu).user, self.alice)


class RegisterTests(AuthApiTestCase):
    def test_register_creates_and_logs_in_the_user(self):
        response = self.post_json('api:register', self.registration_data())

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['user']['username'], 'charlie')
        user = User.objects.get(username='charlie')
        self.assertTrue(user.check_password(STRONG_PASSWORD))  # stored as a hash
        self.assertEqual(self.me()['username'], 'charlie')

    def test_guest_cart_moves_to_the_new_user(self):
        self.client.post(reverse('api:cart_items'), {'product_id': self.cpu.id})

        self.post_json('api:register', self.registration_data())

        self.assertEqual(Cart.objects.get().user, User.objects.get(username='charlie'))

    def test_new_users_cart_is_reduced_to_the_stock(self):
        for _ in range(3):
            self.client.post(reverse('api:cart_items'), {'product_id': self.cpu.id})
        Product.objects.filter(pk=self.cpu.pk).update(quantity=2)

        self.post_json('api:register', self.registration_data())

        item = Cart.objects.get()
        self.assertEqual(item.user, User.objects.get(username='charlie'))
        self.assertEqual(item.quantity, 2)

    def test_wrong_data_is_rejected(self):
        cases = [
            ('password2', {'password2': 'different'}),  # the two passwords differ
            ('username', {'username': 'alice'}),  # already taken
            ('email', {'email': 'not an email'}),
            ('password2', {'password1': '123', 'password2': '123'}),  # too weak (Django reports it here)
            ('first_name', {'first_name': ''}),
        ]
        for field, changes in cases:
            with self.subTest(field=field, changes=changes):
                cache.clear()  # isolate form validation from the rate-limit state
                response = self.post_json('api:register', self.registration_data(**changes))

                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json())

        self.assertFalse(User.objects.filter(username='charlie').exists())


class CsrfProtectionTests(AuthApiTestCase):
    """The test client skips the CSRF check unless it is asked to do it."""

    def setUp(self):
        self.strict = Client(enforce_csrf_checks=True)

    def test_login_without_a_token_is_rejected(self):
        response = self.login(client=self.strict)

        self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.me(self.strict))

    def test_register_and_logout_without_a_token_are_rejected(self):
        response = self.post_json('api:register', self.registration_data(), self.strict)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(username='charlie').exists())

        self.assertEqual(self.strict.post(reverse('api:logout')).status_code, 403)

    def test_login_with_the_token_from_the_csrf_endpoint(self):
        self.strict.get(reverse('api:csrf'))
        token = self.strict.cookies['csrftoken'].value

        response = self.post_json(
            'api:login', {'username': 'alice', 'password': 'pass12345'},
            self.strict, HTTP_X_CSRFTOKEN=token,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.me(self.strict)['username'], 'alice')

    def test_a_logged_in_user_needs_the_token_for_the_cart(self):
        self.strict.force_login(self.alice)
        url = reverse('api:cart_items')

        self.assertEqual(self.strict.post(url, {'product_id': self.cpu.id}).status_code, 403)

        self.strict.get(reverse('api:csrf'))
        token = self.strict.cookies['csrftoken'].value
        response = self.strict.post(url, {'product_id': self.cpu.id}, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)


class ProfileTests(AuthApiTestCase):
    def patch_me(self, data, client=None):
        return (client or self.client).patch(
            reverse('api:me'), data=json.dumps(data), content_type='application/json'
        )

    def test_non_object_json_payload_returns_400(self):
        self.login()
        for payload in ([], 'text', 123, None):
            with self.subTest(payload=payload):
                response = self.client.patch(
                    reverse('api:me'), data=json.dumps(payload), content_type='application/json'
                )
                self.assertEqual(response.status_code, 400)

    def test_guest_cannot_change_a_profile(self):
        self.assertEqual(self.patch_me({'first_name': 'Eve'}).status_code, 403)

    def test_user_can_change_own_profile(self):
        self.login()

        response = self.patch_me({'first_name': 'Alicia', 'last_name': 'Smith', 'email': 'new@example.com'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['user']['first_name'], 'Alicia')
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.first_name, self.alice.last_name, self.alice.email), ('Alicia', 'Smith', 'new@example.com'))
        self.assertEqual(self.alice.username, 'alice')  # not sent, so not changed
        self.assertTrue(self.alice.check_password('pass12345'))

    def test_username_must_be_unique(self):
        User.objects.create_user(username='bob', password='pass12345')
        self.login()

        response = self.patch_me({'username': 'bob'})

        self.assertEqual(response.status_code, 400)
        self.assertIn('username', response.json())
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.username, 'alice')

    def test_user_stays_logged_in_after_changing_username(self):
        self.login()

        # the profile form requires a last name, and alice has none yet
        response = self.patch_me({'username': 'alice2', 'last_name': 'Liddell'})
        self.assertEqual(response.status_code, 200)

        self.assertEqual(self.me()['username'], 'alice2')

    def test_password_cannot_be_changed_here(self):
        self.login()

        self.patch_me({'password': 'hacked12345'})

        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password('pass12345'))

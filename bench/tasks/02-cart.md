title: Remove items from a cart
level: easy
language: python

Add a method `remove(name, quantity=None)` to `Cart` in `shop/cart.py`.

- Without a quantity the item disappears from the cart.
- With a quantity that many pieces are taken away. When none are left, the item disappears.
- `KeyError` when the item is not in the cart.
- `ValueError` when the quantity is below 1 or more than there are. The cart then stays as it was.
=== start: shop/__init__.py
=== start: shop/cart.py
class Cart:
    def __init__(self):
        self.items = {}

    def add(self, name, price, quantity=1):
        _, old = self.items.get(name, (price, 0))
        self.items[name] = (price, old + quantity)

    def total(self):
        return sum(price * quantity for price, quantity in self.items.values())
=== start: tests/test_cart.py
from shop.cart import Cart


def test_total():
    cart = Cart()
    cart.add("pen", 2, 3)
    cart.add("pen", 2)
    assert cart.total() == 8
=== solution: shop/cart.py
class Cart:
    def __init__(self):
        self.items = {}

    def add(self, name, price, quantity=1):
        _, old = self.items.get(name, (price, 0))
        self.items[name] = (price, old + quantity)

    def remove(self, name, quantity=None):
        price, old = self.items[name]
        if quantity is None:
            quantity = old
        elif quantity < 1 or quantity > old:
            raise ValueError("That quantity is not in the cart.")
        if quantity == old:
            del self.items[name]
        else:
            self.items[name] = (price, old - quantity)

    def total(self):
        return sum(price * quantity for price, quantity in self.items.values())
=== hidden: test_remove.py
import pytest

from shop.cart import Cart


@pytest.fixture
def cart():
    cart = Cart()
    cart.add("pen", 2, 3)
    cart.add("book", 10)
    return cart


def test_all(cart):
    cart.remove("pen")
    assert "pen" not in cart.items and cart.total() == 10


def test_some(cart):
    cart.remove("pen", 1)
    assert cart.items["pen"] == (2, 2) and cart.total() == 14


def test_the_last_ones(cart):
    cart.remove("pen", 3)
    assert "pen" not in cart.items


def test_unknown(cart):
    with pytest.raises(KeyError):
        cart.remove("cup")


@pytest.mark.parametrize("quantity", [0, -1, 4])
def test_wrong_quantity(cart, quantity):
    with pytest.raises(ValueError):
        cart.remove("pen", quantity)
    assert cart.items["pen"] == (2, 3)

title: Reserve goods for an order
level: hard
language: python

A shop sells goods that are not there any more, because two people can buy the last piece. Add reservations across `shop/stock.py` and `shop/orders.py`.

In `Stock`:
- `reserve(items, seconds)` takes a dictionary from a product to a quantity and returns a new reservation id. All of it is reserved or nothing: when one product is short, it raises `OutOfStock` with an attribute `missing`, a dictionary from each product that is short to the number of missing pieces. An unknown product counts as 0 pieces. Quantities below 1 or an empty dictionary raise `ValueError`.
- `available(product)` returns what is neither sold nor reserved. `on_hand(product)` keeps returning everything that is not sold.
- A reservation expires when exactly `seconds` have passed. Its goods are then available again, without anybody calling anything.
- `release(id)` gives the goods back. Releasing twice, or an expired or unknown id, does nothing.
- `commit(id)` turns the reservation into a sale. An expired, released, committed or unknown id raises `KeyError`.
- `remove` must not take reserved goods. It raises `OutOfStock` in that case too.

In `Orders`:
- `place(items)` reserves the goods for 15 minutes, charges the card with `payment(total)` and commits. When the payment raises an error, the goods are released and the same error is raised again. When the reservation expired while the payment was running, call `refund(total)` and raise `OrderExpired`.
- An order appears in `history` only when it succeeded.

`Stock` gets the time from `clock`. The existing tests must still pass.
=== start: shop/__init__.py
=== start: shop/stock.py
import time


class OutOfStock(Exception):
    pass


class Stock:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._pieces = {}

    def add(self, product, quantity):
        self._pieces[product] = self._pieces.get(product, 0) + quantity

    def on_hand(self, product):
        return self._pieces.get(product, 0)

    def remove(self, product, quantity):
        if self.on_hand(product) < quantity:
            raise OutOfStock(product)
        self._pieces[product] -= quantity
=== start: shop/orders.py
class Orders:
    def __init__(self, stock, prices, payment, refund):
        self.stock, self.prices, self.payment, self.refund = stock, prices, payment, refund
        self.history = []

    def place(self, items):
        total = sum(self.prices[product] * quantity for product, quantity in items.items())
        self.payment(total)
        for product, quantity in items.items():
            self.stock.remove(product, quantity)
        self.history.append({"items": dict(items), "total": total})
        return total
=== start: tests/test_shop.py
import pytest

from shop.orders import Orders
from shop.stock import OutOfStock, Stock


def test_stock():
    stock = Stock()
    stock.add("pen", 3)
    stock.remove("pen", 2)
    assert stock.on_hand("pen") == 1
    with pytest.raises(OutOfStock):
        stock.remove("pen", 2)


def test_order():
    stock, paid = Stock(), []
    stock.add("pen", 3)
    orders = Orders(stock, {"pen": 5}, paid.append, None)
    assert orders.place({"pen": 2}) == 10
    assert paid == [10] and stock.on_hand("pen") == 1
    assert orders.history == [{"items": {"pen": 2}, "total": 10}]
=== solution: shop/stock.py
import itertools
import time


class OutOfStock(Exception):
    def __init__(self, missing):
        super().__init__(f"Not enough in stock: {missing}")
        self.missing = missing


class Stock:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._pieces = {}
        self._held = {}
        self._ids = itertools.count(1)

    def add(self, product, quantity):
        self._pieces[product] = self._pieces.get(product, 0) + quantity

    def on_hand(self, product):
        return self._pieces.get(product, 0)

    def _live(self):
        now = self.clock()
        self._held = {k: v for k, v in self._held.items() if v[1] > now}
        return self._held

    def available(self, product):
        return self.on_hand(product) - sum(items.get(product, 0) for items, _ in self._live().values())

    def _check(self, items):
        missing = {p: q - self.available(p) for p, q in items.items() if self.available(p) < q}
        if missing:
            raise OutOfStock(missing)

    def remove(self, product, quantity):
        self._check({product: quantity})
        self._pieces[product] = self.on_hand(product) - quantity

    def reserve(self, items, seconds):
        if not items or any(q < 1 for q in items.values()):
            raise ValueError("Nothing to reserve.")
        self._check(items)
        number = next(self._ids)
        self._held[number] = (dict(items), self.clock() + seconds)
        return number

    def release(self, number):
        self._held.pop(number, None)

    def commit(self, number):
        items, _ = self._live().pop(number)
        for product, quantity in items.items():
            self._pieces[product] -= quantity
=== solution: shop/orders.py
class OrderExpired(Exception):
    pass


class Orders:
    def __init__(self, stock, prices, payment, refund):
        self.stock, self.prices, self.payment, self.refund = stock, prices, payment, refund
        self.history = []

    def place(self, items):
        items = dict(items)
        total = sum(self.prices[product] * quantity for product, quantity in items.items())
        reservation = self.stock.reserve(items, 15 * 60)
        try:
            self.payment(total)
        except BaseException:
            self.stock.release(reservation)
            raise
        try:
            self.stock.commit(reservation)
        except KeyError:
            self.refund(total)
            raise OrderExpired("The payment took too long.") from None
        self.history.append({"items": items, "total": total})
        return total
=== hidden: test_reservations.py
import pytest

from shop.orders import OrderExpired, Orders
from shop.stock import OutOfStock, Stock


class Clock:
    now = 0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def stock(clock):
    stock = Stock(clock)
    stock.add("pen", 5)
    stock.add("cup", 1)
    return stock


def test_reserve_and_commit(stock):
    number = stock.reserve({"pen": 3, "cup": 1}, 60)
    assert (stock.available("pen"), stock.on_hand("pen")) == (2, 5)
    stock.commit(number)
    assert (stock.available("pen"), stock.on_hand("pen"), stock.on_hand("cup")) == (2, 2, 0)
    with pytest.raises(KeyError):
        stock.commit(number)


def test_all_or_nothing(stock):
    with pytest.raises(OutOfStock) as error:
        stock.reserve({"pen": 2, "cup": 3, "hat": 4}, 60)
    assert error.value.missing == {"cup": 2, "hat": 4}
    assert stock.available("pen") == 5


def test_missing_counts_reservations(stock):
    stock.reserve({"pen": 4}, 60)
    with pytest.raises(OutOfStock) as error:
        stock.reserve({"pen": 3}, 60)
    assert error.value.missing == {"pen": 2}


def test_expiry(stock, clock):
    number = stock.reserve({"pen": 5}, 60)
    clock.now = 59
    assert stock.available("pen") == 0
    clock.now = 60
    assert stock.available("pen") == 5
    with pytest.raises(KeyError):
        stock.commit(number)
    assert stock.on_hand("pen") == 5


def test_release(stock):
    number = stock.reserve({"pen": 5}, 60)
    other = stock.reserve({"cup": 1}, 60)
    stock.release(number), stock.release(number), stock.release("unknown")
    assert stock.available("pen") == 5 and stock.available("cup") == 0
    with pytest.raises(KeyError):
        stock.commit(number)
    stock.commit(other)


def test_remove_respects_reservations(stock):
    stock.reserve({"pen": 4}, 60)
    with pytest.raises(OutOfStock):
        stock.remove("pen", 2)
    stock.remove("pen", 1)
    assert stock.on_hand("pen") == 4


@pytest.mark.parametrize("items", [{}, {"pen": 0}, {"pen": 1, "cup": -1}])
def test_wrong_quantities(stock, items):
    with pytest.raises(ValueError):
        stock.reserve(items, 60)


def test_the_dictionary_may_change_later(stock):
    items = {"pen": 2}
    number = stock.reserve(items, 60)
    items["pen"] = 5
    stock.commit(number)
    assert stock.on_hand("pen") == 3


def orders(stock, payment, refunds):
    return Orders(stock, {"pen": 5, "cup": 7}, payment, refunds.append)


def test_failed_payment(stock):
    def payment(total):
        assert stock.available("pen") == 3
        raise RuntimeError("card refused")
    refunds, shop = [], None
    shop = orders(stock, payment, refunds)
    with pytest.raises(RuntimeError, match="card refused"):
        shop.place({"pen": 2})
    assert stock.available("pen") == 5 and shop.history == [] and refunds == []


def test_no_payment_without_goods(stock):
    paid = []
    with pytest.raises(OutOfStock):
        orders(stock, paid.append, []).place({"cup": 2})
    assert paid == []


def test_slow_payment(stock, clock):
    def payment(total):
        clock.now += 15 * 60
    refunds = []
    shop = orders(stock, payment, refunds)
    with pytest.raises(OrderExpired):
        shop.place({"pen": 2})
    assert refunds == [10] and shop.history == [] and stock.available("pen") == 5


def test_good_order(stock, clock):
    def payment(total):
        clock.now += 15 * 60 - 1
    shop = orders(stock, payment, [])
    assert shop.place({"pen": 2, "cup": 1}) == 17
    assert shop.history == [{"items": {"pen": 2, "cup": 1}, "total": 17}] and stock.on_hand("cup") == 0

import pytest
import sqlite3
from repository import StoreRepository
from cart import ShoppingCart
from checkout import CheckoutService
from payments import FakePaymentGateway

@pytest.fixture
def repo(tmp_path):
    """Provides a fresh, isolated database for each test."""
    db_file = tmp_path / "test_shop.db"
    repo = StoreRepository(str(db_file))
    conn = repo.connect()
    conn.executescript('''
        CREATE TABLE products (sku TEXT PRIMARY KEY, name TEXT, price REAL, stock INTEGER);
        CREATE TABLE saved_cart (user_id TEXT, sku TEXT, quantity INTEGER);
        CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, amount REAL, status TEXT, request_id TEXT);
        INSERT INTO products VALUES ('APPLE', 'Apple', 2.0, 10);
        INSERT INTO products VALUES ('BANANA', 'Banana', 1.5, 5);
    ''')
    conn.commit()
    conn.close()
    return repo

@pytest.fixture
def cart(repo):
    return ShoppingCart('user_123', repo)

# --- 1. Cart Management Tests ---

def test_add_valid_quantity(cart):
    assert cart.add_item('APPLE', 3) == True
    assert cart.lines[0].quantity == 3

def test_add_negative_quantity(cart):
    # Defect 4 Fix: Should reject negative/zero quantities
    assert cart.add_item('APPLE', -5) == False
    assert len(cart.lines) == 0

def test_add_insufficient_stock(cart):
    assert cart.add_item('BANANA', 10) == False
    assert len(cart.lines) == 0

def test_add_duplicate_item_updates_quantity(cart):
    cart.add_item('APPLE', 2)
    cart.add_item('APPLE', 3)
    assert len(cart.lines) == 1
    assert cart.lines[0].quantity == 5

def test_remove_item_updates_cart(cart):
    cart.add_item('APPLE', 5)
    cart.remove_item('APPLE', 2)
    assert cart.lines[0].quantity == 3
    cart.remove_item('APPLE') # removes rest
    assert len(cart.lines) == 0

# --- 2. Discount & Calculation Tests ---

def test_discount_floor_zero(cart):
    # Defect 6 Fix: Flat discounts shouldn't result in negative totals
    cart.add_item('APPLE', 1) # $2.00
    cart.apply_discount('SAVE15') # -$15.00
    assert cart.total() == 0.0

def test_discount_invalidates_on_cart_change(cart):
    # Defect 5 Fix: Altering cart must reset discount
    cart.add_item('APPLE', 5) # $10
    cart.apply_discount('WELCOME10') # 10% off -> $9
    assert cart.total() == 9.0
    cart.add_item('APPLE', 1) # Add another $2
    assert cart.total() == 12.0 # Discount should drop, total goes back to raw subtotal

# --- 3. Persistence Tests ---

def test_save_and_load_cart(repo):
    cart1 = ShoppingCart('user_123', repo)
    cart1.add_item('APPLE', 4)
    cart1.save()
    
    cart2 = ShoppingCart('user_123', repo)
    cart2.load()
    assert len(cart2.lines) == 1
    assert cart2.lines[0].quantity == 4

def test_list_orders_data_leak(repo):
    # Defect 3 Fix: Users should only see their own orders
    repo.save_order('user_123', 10.0, 'paid', 'req1')
    repo.save_order('hacker_999', 50.0, 'paid', 'req2')
    orders = repo.list_orders('user_123')
    assert len(orders) == 1
    assert orders[0][1] == 'user_123'

# --- 4. Checkout & Payment Tests ---

def test_checkout_empty_cart(cart, repo):
    service = CheckoutService(repo, FakePaymentGateway())
    result = service.checkout(cart, 'tok_123', 'req_1')
    assert result.status == 'empty'

def test_checkout_declines_payment(cart, repo):
    # Defect 7 & 8 Fix: Failed payments shouldn't wipe cart or steal stock
    cart.add_item('APPLE', 5)
    service = CheckoutService(repo, FakePaymentGateway(should_approve=False))
    result = service.checkout(cart, 'tok_bad', 'req_1')
    
    assert result.status == 'declined'
    assert len(cart.lines) == 1 # Cart not wiped
    assert repo.get_product('APPLE').stock == 10 # Stock not depleted

def test_checkout_success_clears_cart_updates_stock(cart, repo):
    cart.add_item('APPLE', 5)
    service = CheckoutService(repo, FakePaymentGateway(should_approve=True))
    result = service.checkout(cart, 'tok_good', 'req_1')
    
    assert result.status == 'paid'
    assert len(cart.lines) == 0 # Cart cleared
    assert repo.get_product('APPLE').stock == 5 # Stock depleted

def test_checkout_payment_exception(cart, repo):
    # Ensure system handles unexpected gateway crashes safely
    class CrashingGateway:
        def charge(self, amount, token): raise Exception("Gateway down")
        
    cart.add_item('APPLE', 2)
    service = CheckoutService(repo, CrashingGateway())
    result = service.checkout(cart, 'tok_123', 'req_1')
    
    assert result.status == 'payment_error'
    assert len(cart.lines) == 1 # Cart preserved
import enum
from datetime import datetime

from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()

# ================= ENUMS =================

class UserRole(enum.Enum):
    SUPER_ADMIN = "super_admin"
    SELLER = "seller"
    SCHOOL = "school"
    STUDENT = "student"


class ShipmentStatus(enum.Enum):
    ON_THE_WAY = "ON_THE_WAY"
    PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
    DELIVERED = "DELIVERED"


class CategoryType(enum.Enum):
    STUDENT = "student"
    STAFF = "staff"


# ================= USER =================

class User(db.Model):

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)

    full_name = db.Column(db.String(120), nullable=False)

    # Students login with phone
    phone_number = db.Column(db.String(20), unique=True, nullable=True)

    # Admin / School / Seller login with username
    username = db.Column(db.String(80), unique=True, nullable=True)

    email = db.Column(db.String(120), nullable=True)

    # 🔐 PASSWORD HASH COLUMN (THIS WAS MISSING)
    password_hash = db.Column(db.String(255), nullable=False)

    role = db.Column(db.Enum(UserRole), nullable=False)

    is_active = db.Column(db.Boolean, default=True)

    school_id = db.Column(
        db.Integer,
        db.ForeignKey("schools.id"),
        nullable=True,
        index=True
    )

    seller_id = db.Column(
        db.Integer,
        db.ForeignKey("sellers.id"),
        nullable=True,
        index=True
    )

    expo_push_token = db.Column(db.String(255), nullable=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # ================================
    # PASSWORD METHODS
    # ================================

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, password)

    # ================================
    # OPTIONAL HELPER (GOOD PRACTICE)
    # ================================

    def to_dict(self):
        return {
            "id": self.id,
            "full_name": self.full_name,
            "phone_number": self.phone_number,
            "username": self.username,
            "role": self.role.value,
            "school_id": self.school_id,
            "seller_id": self.seller_id,
            "created_at": self.created_at.isoformat()
        }


# ================= SELLER =================

class Seller(db.Model):
    __tablename__ = "sellers"

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(200), nullable=False)
    company_name = db.Column(db.String(200))
    contact_person = db.Column(db.String(100))
    contact_phone = db.Column(db.String(20))
    contact_email = db.Column(db.String(120))
    address = db.Column(db.Text)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    users = db.relationship("User", backref="seller_info", lazy=True)
    inventory = db.relationship("SellerInventory", backref="seller", cascade="all, delete-orphan", lazy=True)
    shipments = db.relationship("Shipment", backref="from_seller", lazy=True)
    orders = db.relationship("OrderItem", backref="seller_orders", lazy=True)


# ================= SCHOOL =================

class School(db.Model):
    __tablename__ = "schools"

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(200), nullable=False)
    address = db.Column(db.Text)
    contact_person = db.Column(db.String(100))
    contact_phone = db.Column(db.String(20))
    contact_email = db.Column(db.String(120))

    commission_percentage = db.Column(db.Float, default=0.0)
    coin_balance = db.Column(db.Float, default=0.0)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    users = db.relationship("User", backref="school_info", lazy=True)
    inventory = db.relationship("SchoolInventory", backref="school", cascade="all, delete-orphan", lazy=True)
    shipments = db.relationship("Shipment", backref="to_school", lazy=True)
    staff_orders = db.relationship("StaffOrder", backref="school", lazy=True)
    student_orders = db.relationship("Order", backref="school", lazy=True)


# ================= PRODUCT =================

class Product(db.Model):

    __tablename__ = "products"

    # ===============================
    # CORE FIELDS
    # ===============================

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)

    sku = db.Column(db.String(100), unique=True, nullable=False)
    category = db.Column(db.String(50))

    real_price = db.Column(db.Float, default=0.0)
    unit_price = db.Column(db.Float, default=0.0)

    # 🔥 IMPORTANT: SOFT DELETE FLAG
    is_deleted = db.Column(db.Boolean, default=False)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # ===============================
    # RELATIONSHIPS
    # ===============================

    sizes = db.relationship(
        "ProductSize",
        backref="product",
        cascade="all, delete-orphan",
        lazy=True
    )

    seller_inventory = db.relationship(
        "SellerInventory",
        backref="product",
        cascade="all, delete-orphan",
        lazy=True
    )

    school_inventory = db.relationship(
        "SchoolInventory",
        backref="product",
        cascade="all, delete-orphan",
        lazy=True
    )

    shipment_items = db.relationship(
        "ShipmentItem",
        backref="product",
        cascade="all, delete-orphan",
        lazy=True
    )

    # ⚠️ KEEP HISTORY → DO NOT CASCADE DELETE
    order_items = db.relationship(
        "OrderItem",
        backref="product",
        lazy=True
    )

    images = db.relationship(
        "ProductImage",
        back_populates="product",
        cascade="all, delete-orphan",
        lazy=True
    )

    # ===============================
    # OPTIONAL (DEBUG FRIENDLY)
    # ===============================

    def __repr__(self):
        return f"<Product {self.id} - {self.name} - Deleted: {self.is_deleted}>"

# ================= INVENTORY =================

from datetime import datetime
# from models import db


class SellerPayment(db.Model):
    __tablename__ = "seller_payments"

    id = db.Column(db.Integer, primary_key=True)

    # =========================================
    # RELATIONS
    # =========================================

    seller_id = db.Column(
        db.Integer,
        db.ForeignKey("sellers.id"),
        nullable=False
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=True
    )

    # =========================================
    # PAYMENT PERIOD
    # =========================================

    from_date = db.Column(db.Date, nullable=False)
    to_date = db.Column(db.Date, nullable=False)

    # =========================================
    # PAYMENT CORE
    # =========================================

    paid_amount = db.Column(db.Float, nullable=False)

    # ✅ NEW — PAYMENT MODE
    payment_mode = db.Column(
        db.String(20),
        nullable=False
    )
    # Values: CASH, CHEQUE, RTGS, NEFT, NET_BANKING

    # ✅ NEW — FLEXIBLE DETAILS STORAGE
    payment_details = db.Column(
        db.JSON,
        nullable=True
    )
    """
    Example structures:

    CASH:
    {}

    CHEQUE:
    {
        "date": "2026-04-14",
        "cheque_no": "123456",
        "cheque_name": "ABC Pvt Ltd",
        "bank_name": "HDFC Bank",
        "account_number": "XXXXXX"
    }

    RTGS / NEFT:
    {
        "date": "2026-04-14",
        "sender_bank": "ICICI",
        "sender_account": "XXXX",
        "sender_name": "John",
        "ref_no": "UTR123456",
        "receiver_bank": "HDFC",
        "receiver_account": "XXXX",
        "receiver_name": "Seller Name",
        "ifsc": "HDFC0001234"
    }

    NET BANKING:
    {
        "date": "2026-04-14",
        "sender_bank": "SBI",
        "sender_account": "XXXX",
        "sender_name": "John",
        "receiver_bank": "HDFC",
        "receiver_account": "XXXX",
        "receiver_name": "Seller",
        "sender_upi": "abc@upi",
        "receiver_upi": "xyz@upi"
    }
    """

    # =========================================
    # AUDIT
    # =========================================

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    # =========================================
    # RELATIONSHIPS
    # =========================================

    seller = db.relationship("Seller", lazy=True)
    product = db.relationship("Product", lazy=True)

    # =========================================
    # HELPER METHOD (VERY USEFUL)
    # =========================================

    def to_dict(self):
        return {
            "id": self.id,
            "seller_id": self.seller_id,
            "product_id": self.product_id,
            "from_date": self.from_date.isoformat() if self.from_date else None,
            "to_date": self.to_date.isoformat() if self.to_date else None,
            "paid_amount": self.paid_amount,
            "payment_mode": self.payment_mode,
            "payment_details": self.payment_details,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }

    # =========================================
    # DEBUG FRIENDLY
    # =========================================

    def __repr__(self):
        return f"<SellerPayment {self.id} | Seller {self.seller_id} | ₹{self.paid_amount} | {self.payment_mode}>"
    
class SellerInventory(db.Model):

    __tablename__ = "seller_inventory"

    id = db.Column(db.Integer, primary_key=True)

    seller_id = db.Column(
        db.Integer,
        db.ForeignKey("sellers.id"),
        nullable=False
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=False
    )

    size_id = db.Column(
        db.Integer,
        db.ForeignKey("product_sizes.id"),
        nullable=False
    )

    size = db.relationship("ProductSize")

    total_allocated = db.Column(db.Integer, default=0)
    sent_stock = db.Column(db.Integer, default=0)
    remaining_stock = db.Column(db.Integer, default=0)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint(
            "seller_id",
            "product_id",
            "size_id"
        ),

        db.Index(
            "ix_seller_inventory_product",
            "product_id"
        ),
    )

class SchoolInventory(db.Model):
    __tablename__ = "school_inventory"

    id = db.Column(db.Integer, primary_key=True)

    # ===============================
    # RELATION KEYS
    # ===============================

    school_id = db.Column(
        db.Integer,
        db.ForeignKey("schools.id"),
        nullable=False
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=False
    )

    # 🔥 NEW — SIZE SUPPORT
    size_id = db.Column(
        db.Integer,
        db.ForeignKey("product_sizes.id"),
        nullable=False
    )

    category = db.Column(
        db.Enum(CategoryType),
        nullable=False
    )

    # Relationships
    size = db.relationship("ProductSize")

    # ===============================
    # CURRENT STOCK
    # ===============================

    quantity = db.Column(
        db.Integer,
        default=0,
        nullable=False
    )

    # ===============================
    # TRACKING METRICS
    # ===============================

    total_received = db.Column(
        db.Integer,
        default=0,
        nullable=False
    )

    total_sold = db.Column(
        db.Integer,
        default=0,
        nullable=False
    )

    total_adjusted = db.Column(
        db.Integer,
        default=0,
        nullable=False
    )

    # ===============================
    # REPLENISHMENT CONTROL
    # ===============================

    low_stock_threshold = db.Column(
        db.Integer,
        default=10,
        nullable=False
    )

    last_restocked_at = db.Column(db.DateTime)

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow,
        nullable=False
    )

    updated_at = db.Column(
        db.DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False
    )

    # 🔥 UNIQUE PER SCHOOL + PRODUCT + SIZE + CATEGORY
    __table_args__ = (
        db.UniqueConstraint(
            "school_id",
            "product_id",
            "size_id",
            "category",
            name="unique_school_product_size_category"
        ),

        db.Index(
            "ix_school_inventory_product",
            "product_id"
        ),
    )

    # ===================================================
    # SAFE HELPER METHODS
    # ===================================================

    def receive_stock(self, qty: int):
        if qty <= 0:
            raise ValueError("Receive quantity must be positive")

        self.quantity = (self.quantity or 0) + qty
        self.total_received = (self.total_received or 0) + qty
        self.last_restocked_at = datetime.now(timezone.utc)

    def sell_stock(self, qty: int):
        if qty <= 0:
            raise ValueError("Sell quantity must be positive")

        if qty > (self.quantity or 0):
            raise ValueError("Insufficient stock")

        self.quantity = (self.quantity or 0) - qty
        self.total_sold = (self.total_sold or 0) + qty

    def adjust_stock(self, qty: int):
        if qty == 0:
            return

        new_quantity = self.quantity + qty

        if new_quantity < 0:
            raise ValueError("Adjustment would result in negative stock")

        self.quantity = new_quantity
        self.total_adjusted += qty

    def is_low_stock(self) -> bool:
        return self.quantity <= self.low_stock_threshold

# ================= SHIPMENTS =================

class Shipment(db.Model):
    __tablename__ = "shipments"

    id = db.Column(db.Integer, primary_key=True)

    from_seller_id = db.Column(db.Integer, db.ForeignKey("sellers.id"), nullable=False)
    to_school_id = db.Column(db.Integer, db.ForeignKey("schools.id"), nullable=False)

    status = db.Column(db.Enum(ShipmentStatus), default=ShipmentStatus.ON_THE_WAY)

    tracking_number = db.Column(db.String(100))
    notes = db.Column(db.Text)

    estimated_delivery = db.Column(db.DateTime)
    actual_delivery = db.Column(db.DateTime)
    received_at = db.Column(db.DateTime)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    items = db.relationship("ShipmentItem", backref="shipment", lazy=True)


class ShipmentItem(db.Model):
    __tablename__ = "shipment_items"

    id = db.Column(db.Integer, primary_key=True)

    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=False)
    
    size_id = db.Column(
        db.Integer,
        db.ForeignKey("product_sizes.id"),
        nullable=True
    )

    size = db.relationship("ProductSize")

    category = db.Column(db.Enum(CategoryType), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Float, default=0.0)


# ================= ORDERS =================

class Order(db.Model):
    __tablename__ = "orders"

    id = db.Column(db.Integer, primary_key=True)

    student_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=True,
        index=True
    )

    # Relationship
    student = db.relationship("User", foreign_keys=[student_id])

    school_id = db.Column(
        db.Integer,
        db.ForeignKey("schools.id"),
        nullable=False,
        index=True
    )

    total_amount = db.Column(db.Float, default=0.0)

    status = db.Column(db.String(50), default="PENDING")

    payment_status = db.Column(db.String(50), default="PENDING")

    payment_mode = db.Column(db.String(20), nullable=False, default="ONLINE")

    payment_id = db.Column(db.String(255))
    confirmation_token = db.Column(db.String(20), unique=True)
    pickup_code = db.Column(db.String(6))
    pickup_confirmed_at = db.Column(db.DateTime)

    notes = db.Column(db.Text)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    completed_at = db.Column(db.DateTime)

    # ===============================
    # 🔥 NEW FIELDS
    # ===============================
    commission_added = db.Column(db.Boolean, default=False)
    returned = db.Column(db.Boolean, default=False)

    # Relationships
    items = db.relationship("OrderItem", backref="order", lazy=True)

    # ===================================================
    # 💰 ADD COMMISSION
    # ===================================================
    def add_commission_to_school(self):
        """
        Call ONLY when order is completed
        """
        from models import School

        if self.commission_added:
            return 0

        school = db.session.get(School, self.school_id)

        if not school:
            return 0

        commission = (self.total_amount * school.commission_percentage) / 100

        school.coin_balance += commission

        self.commission_added = True

        return commission

    # ===================================================
    # 🔁 REVERSE COMMISSION (FOR RETURN)
    # ===================================================
    def reverse_commission(self):
        """
        Call ONLY when order is returned
        """
        from models import School

        if not self.commission_added:
            return 0

        school = db.session.get(School, self.school_id)

        if not school:
            return 0

        commission = (self.total_amount * school.commission_percentage) / 100

        school.coin_balance -= commission

        return commission

    # ===================================================
    # 📦 RESTORE STOCK (FOR RETURN)
    # ===================================================
    def restore_inventory(self):
        """
        Add stock back to SchoolInventory
        """
        from models import SchoolInventory

        for item in self.items:
            inventory = SchoolInventory.query.filter_by(
                school_id=self.school_id,
                product_id=item.product_id,
                size_id=item.size_id
            ).first()

            if inventory:
                inventory.quantity += item.quantity
                inventory.total_adjusted += item.quantity

    # ===================================================
    # 🔥 COMPLETE RETURN PROCESS (MAIN METHOD)
    # ===================================================
    def process_return(self):
        """
        Full return logic:
        - restore stock
        - reverse commission
        - mark returned
        """
        if self.returned:
            return 0

        # Restore stock
        self.restore_inventory()

        # Reverse commission
        commission = self.reverse_commission()

        # Mark returned
        self.returned = True
        self.status = "RETURNED"

        return commission


class OrderItem(db.Model):
    __tablename__ = "order_items"

    id = db.Column(db.Integer, primary_key=True)

    order_id = db.Column(
        db.Integer,
        db.ForeignKey("orders.id"),
        nullable=False,
        index=True
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=False,
        index=True
    )

    size_id = db.Column(
        db.Integer,
        db.ForeignKey("product_sizes.id"),
        nullable=False
    )

    # ⭐ ADD THIS (VERY IMPORTANT)
    seller_id = db.Column(
        db.Integer,
        db.ForeignKey("sellers.id"),
        nullable=False,
        index=True
    )

    size = db.relationship("ProductSize")

    # ⭐ ADD RELATION
    seller = db.relationship("Seller")

    quantity = db.Column(db.Integer, nullable=False)

    unit_price = db.Column(db.Float, default=0.0)

    total_price = db.Column(db.Float, default=0.0)


# ================= STAFF ORDERS =================

class StaffOrder(db.Model):
    __tablename__ = "staff_orders"

    id = db.Column(db.Integer, primary_key=True)

    school_id = db.Column(
        db.Integer,
        db.ForeignKey("schools.id"),
        nullable=False,
        index=True
    )

    total_amount = db.Column(db.Float, default=0.0)
    status = db.Column(db.String(20), default="pending")

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    completed_at = db.Column(db.DateTime)

    # 🔥 NEW FIELD (IMPORTANT)
    commission_added = db.Column(db.Boolean, default=False)

    # Relationships
    items = db.relationship("StaffOrderItem", backref="staff_order", lazy=True)

    # ===============================
    # HELPER METHOD (FOR COMMISSION)
    # ===============================
    def add_commission_to_school(self):
        """
        Call this ONLY when staff order is completed
        """
        from models import School  # adjust import path if needed

        if self.commission_added:
            return 0  # prevent duplicate commission

        school = db.session.get(School, self.school_id)

        if not school:
            return 0

        commission = (self.total_amount * school.commission_percentage) / 100

        school.coin_balance += commission

        self.commission_added = True

        return commission


class StaffOrderItem(db.Model):
    __tablename__ = "staff_order_items"

    id = db.Column(db.Integer, primary_key=True)

    staff_order_id = db.Column(
        db.Integer,
        db.ForeignKey("staff_orders.id"),
        nullable=False,
        index=True
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=False
    )
    
    size_id = db.Column(
        db.Integer,
        db.ForeignKey("product_sizes.id"),
        nullable=False
    )

    size = db.relationship("ProductSize") 

    quantity = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Float, nullable=False)
    total_price = db.Column(db.Float, nullable=False)

    # ✅ ADD THIS RELATIONSHIP
    product = db.relationship("Product", lazy="joined")


# ================= PRODUCT SIZE =================

class ProductSize(db.Model):

    __tablename__ = "product_sizes"

    id = db.Column(db.Integer, primary_key=True)

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=False,
        index=True
    )

    size = db.Column(db.String(50), nullable=False)

    quantity = db.Column(db.Integer, default=0)

    # NEW
    real_price = db.Column(db.Float, default=0.0)
    discounted_price = db.Column(db.Float, default=0.0)


# ================= AUDIT LOG =================

class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)

    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    action = db.Column(db.String(100), nullable=False)

    table_name = db.Column(db.String(50))
    record_id = db.Column(db.Integer)

    old_values = db.Column(db.JSON)
    new_values = db.Column(db.JSON)

    timestamp = db.Column(db.DateTime, default=datetime.utcnow)

# ================= DISPATCH =================

class AdminDispatchInstruction(db.Model):
    __tablename__ = "admin_dispatch_instructions"

    id = db.Column(db.Integer, primary_key=True)

    seller_id = db.Column(db.Integer, db.ForeignKey("sellers.id"), nullable=False)
    school_id = db.Column(db.Integer, db.ForeignKey("schools.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=False)

    seller = db.relationship("Seller", backref="dispatch_instructions")
    school = db.relationship("School", backref="dispatch_instructions")
    product = db.relationship("Product", backref="dispatch_instructions")

    category = db.Column(db.String(10), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)

    size_id = db.Column(db.Integer, db.ForeignKey("product_sizes.id"), nullable=True)
    size = db.relationship("ProductSize")

    status = db.Column(db.String(20), default="PENDING")

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    fulfilled_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)
    
class ProductImage(db.Model):

    __tablename__ = "product_images"

    id = db.Column(db.Integer, primary_key=True)

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=False
    )

    school_id = db.Column(
        db.Integer,
        db.ForeignKey("schools.id"),
        nullable=True
    )

    image_url = db.Column(db.String(500), nullable=False)

    display_order = db.Column(db.Integer, default=1)

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    product = db.relationship(
        "Product",
        back_populates="images"
    )

    __table_args__ = (
        db.Index(
            "ix_product_images_product_display",
            "product_id",
            "display_order",
            "id"
        ),
    )
    
class SellerSchoolProduct(db.Model):
    __tablename__ = "seller_school_products"

    id = db.Column(db.Integer, primary_key=True)

    seller_id = db.Column(
        db.Integer,
        db.ForeignKey("sellers.id"),
        nullable=False
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=False
    )

    school_id = db.Column(
        db.Integer,
        db.ForeignKey("schools.id"),
        nullable=False
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    # Relationships
    seller = db.relationship("Seller", backref="seller_school_products")
    product = db.relationship("Product", backref="seller_school_products")
    school = db.relationship("School", backref="seller_school_products")

    # Prevent duplicates
    __table_args__ = (
        db.UniqueConstraint(
            "seller_id",
            "product_id",
            "school_id",
            name="unique_seller_product_school"
        ),

        db.Index(
            "ix_ssp_product_school",
            "product_id",
            "school_id"
        ),

        db.Index(
            "ix_ssp_school_product",
            "school_id",
            "product_id"
        ),
    )
    
# ================= INVENTORY LEDGER =================
from datetime import datetime, timezone
# from models import db, CategoryType


class InventoryLedger(db.Model):

    __tablename__ = "inventory_ledger"

    id = db.Column(db.Integer, primary_key=True)

    # =========================================
    # PRODUCT CONTEXT
    # =========================================
    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=True
    )

    size_id = db.Column(
        db.Integer,
        db.ForeignKey("product_sizes.id"),
        nullable=True
    )

    # 🔥 NEW: CATEGORY (CRITICAL FOR CONSISTENCY)
    category = db.Column(
        db.Enum(CategoryType),
        nullable=True
    )

    # =========================================
    # OWNER (VERY IMPORTANT)
    # =========================================
    seller_id = db.Column(
        db.Integer,
        db.ForeignKey("sellers.id"),
        nullable=True
    )

    school_id = db.Column(
        db.Integer,
        db.ForeignKey("schools.id"),
        nullable=True
    )

    # =========================================
    # TRANSACTION DETAILS
    # =========================================
    action = db.Column(db.String(100))
    # e.g. SCHOOL_RECEIVED, ORDER_SOLD, ADJUSTMENT

    transaction_type = db.Column(db.String(50))
    # SELLER_ADD, SELLER_UPDATE, SENT_TO_SCHOOL, RETURNED_FROM_SCHOOL, SCHOOL_PURCHASE, STUDENT_PURCHASE

    description = db.Column(db.String(255))
    # e.g. "Seller 2 → School 5"

    # =========================================
    # AMOUNT DETAILS
    # =========================================
    quantity = db.Column(db.Integer)
    # stock movement amount

    balance_after = db.Column(db.Integer)
    # stock after transaction

    # =========================================
    # TRACEABILITY
    # =========================================
    reference_type = db.Column(db.String(50))
    # e.g. SchoolStockRequest, Order, Manual

    reference_id = db.Column(db.Integer)

    # =========================================
    # TIMESTAMP
    # =========================================
    created_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc)
    )

    # =========================================
    # RELATIONSHIPS
    # =========================================
    size = db.relationship("ProductSize")

    # OPTIONAL (good for debugging & logs)
    def __repr__(self):
        return f"<Ledger {self.action} {self.transaction_type} {self.quantity} | Cat: {self.category}>"
    

from datetime import datetime

from sqlalchemy import CheckConstraint


class SchoolStockRequest(db.Model):

    __tablename__ = "school_stock_requests"

    id = db.Column(db.Integer, primary_key=True)

    # ====================================
    # RELATIONS
    # ====================================

    school_id = db.Column(
        db.Integer,
        db.ForeignKey("schools.id"),
        nullable=False
    )

    seller_id = db.Column(
        db.Integer,
        db.ForeignKey("sellers.id"),
        nullable=False
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id"),
        nullable=False
    )

    size_id = db.Column(
        db.Integer,
        db.ForeignKey("product_sizes.id"),
        nullable=True
    )

    # ====================================
    # REQUEST DETAILS
    # ====================================

    quantity = db.Column(
        db.Integer,
        nullable=False
    )

    # SCHOOL_TO_SELLER or SELLER_TO_SCHOOL
    request_type = db.Column(
        db.String(30),
        nullable=False
    )

    # PENDING / APPROVED / REJECTED / SHIPPED / RECEIVED
    status = db.Column(
        db.String(20),
        default="PENDING"
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    approved_at = db.Column(
        db.DateTime
    )

    shipped_at = db.Column(
        db.DateTime
    )

    received_at = db.Column(
        db.DateTime
    )

    # ====================================
    # RELATIONSHIPS
    # ====================================

    school = db.relationship(
        "School",
        backref="stock_requests"
    )

    seller = db.relationship(
        "Seller",
        backref="stock_requests"
    )

    product = db.relationship(
        "Product"
    )

    size = db.relationship(
        "ProductSize"
    )

    # ====================================
    # VALIDATION
    # ====================================

    __table_args__ = (

        CheckConstraint(
            "quantity > 0",
            name="check_stock_request_quantity_positive"
        ),

    )

    # ====================================
    # HELPER METHOD
    # ====================================

    def to_dict(self):

        return {
            "request_id": self.id,
            "school_id": self.school_id,
            "seller_id": self.seller_id,
            "product_id": self.product_id,
            "size_id": self.size_id,
            "quantity": self.quantity,
            "request_type": self.request_type,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "approved_at": self.approved_at.isoformat() if self.approved_at else None,
            "shipped_at": self.shipped_at.isoformat() if self.shipped_at else None,
            "received_at": self.received_at.isoformat() if self.received_at else None,
        }
        
class StockRequestStatus(enum.Enum):

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SHIPPED = "SHIPPED"
    RECEIVED = "RECEIVED"
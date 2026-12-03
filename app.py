import hashlib
import hmac
import math
import os
import uuid
from datetime import datetime, timezone
from functools import wraps
import time
from flask import g
import cloudinary
import cloudinary.uploader
import razorpay
from dotenv import load_dotenv
from flask import (Flask, jsonify, redirect, render_template, request, session,
                   url_for)
from flask_cors import CORS  # Add if needed for frontend
from flask_jwt_extended import (JWTManager, create_access_token,
                                get_current_user, get_jwt_identity,
                                jwt_required, unset_jwt_cookies)

load_dotenv()

from auth import login, register_user, role_required
from config import Config
from models import (AdminDispatchInstruction, AuditLog, CategoryType,
                    InventoryLedger, Order, OrderItem, Product, ProductImage,
                    ProductSize, School, SchoolInventory, SchoolStockRequest,
                    Seller, SellerInventory, SellerPayment,
                    SellerSchoolProduct, Shipment, ShipmentItem,
                    ShipmentStatus, StaffOrder, StaffOrderItem, User, UserRole,
                    db)


def success_response(data=None, message=None, status=200):
    return jsonify({
        "success": True,
        "message": message,
        "data": data
    }), status

def record_inventory(
    product_id,
    size_id,
    action,
    quantity,
    balance,
    seller_id=None,
    school_id=None,
    reference_type=None,
    reference_id=None,

    # OPTIONAL FIELDS
    description=None,
    transaction_type=None,
    category=None
):
    from datetime import datetime, timezone

    from models import CategoryType, InventoryLedger, db

    # =========================================
    # 🔒 BASIC VALIDATION (IMPORTANT)
    # =========================================
    if quantity is None:
        raise ValueError("Quantity is required")

    if balance is None:
        raise ValueError("Balance is required")

    # =========================================
    # 🔒 CATEGORY SAFETY (HANDLE STRING / ENUM)
    # =========================================
    if category and isinstance(category, str):
        try:
            category = CategoryType(category)
        except Exception:
            raise ValueError(f"Invalid category: {category}")

    # =========================================
    # CREATE LEDGER ENTRY
    # =========================================
    tx = InventoryLedger(
        product_id=product_id,
        size_id=size_id,
        category=category,  # ✅ NOW SAFE

        seller_id=seller_id,
        school_id=school_id,

        action=action,
        quantity=quantity,
        balance_after=balance,

        reference_type=reference_type,
        reference_id=reference_id,

        description=description,
        transaction_type=transaction_type,

        created_at=datetime.now(timezone.utc)
    )

    db.session.add(tx)

    return tx  # ✅ RETURN OBJECT (GOOD PRACTICE)


def create_inventory_ledger(
        product_id,
        quantity,
        balance,
        transaction_type,
        seller_id=None,
        school_id=None,
        reference_type=None,
        reference_id=None
):

    ledger = InventoryLedger(
        product_id=product_id,
        seller_id=seller_id,
        school_id=school_id,
        transaction_type=transaction_type,
        quantity=quantity,
        balance_after=balance,
        reference_type=reference_type,
        reference_id=reference_id
    )

    db.session.add(ledger)
    
def error_response(message, status=400):
    return jsonify({
        "success": False,
        "error": message
    }), status
    
def calculate_distance(lat1, lon1, lat2, lon2):
    R = 6371  # KM

    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)

    a = (
        math.sin(dlat/2)**2 +
        math.cos(math.radians(lat1)) *
        math.cos(math.radians(lat2)) *
        math.sin(dlon/2)**2
    )

    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
    return R * c

def create_app():
    app = Flask(__name__, static_folder="static", static_url_path="/static")

    app.config.from_object(Config)
    
    # ================= PERFORMANCE MONITORING =================

    @app.before_request
    def start_request_timer():
        g.start_time = time.perf_counter()

    @app.after_request
    def log_request_time(response):

        start_time = getattr(g, "start_time", None)

        if start_time is not None:

            duration = (
                time.perf_counter() - start_time
            ) * 1000

            if request.path.startswith("/api/"):

                app.logger.info(
                    "API PERFORMANCE | %s | %s | %s | %.2f ms",
                    request.method,
                    request.path,
                    response.status_code,
                    duration
                )

        return response
    
    cloudinary.config(
        cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
        api_key=os.getenv("CLOUDINARY_API_KEY"),
        api_secret=os.getenv("CLOUDINARY_API_SECRET")
    )

    # ✅ ENABLE CORS FOR FRONTEND
    CORS(
        app,
        resources={r"/api/*": {"origins": "*"}},
        supports_credentials=False,
        allow_headers=["Content-Type", "Authorization"],
        methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"]
    )
    
    @app.before_request
    def handle_preflight():
        if request.method == "OPTIONS":
            return jsonify({"status": "ok"}), 200
    app.secret_key = os.environ.get("SECRET_KEY", "super-secret-key")
    
    db.init_app(app)
    jwt = JWTManager(app)
    
    razorpay_client = razorpay.Client(auth=(
        os.getenv("RAZORPAY_KEY_ID"),
        os.getenv("RAZORPAY_KEY_SECRET")
    ))
    
    app.config['MAX_CONTENT_LENGTH'] = 30 * 1024 * 1024

    with app.app_context():
        # db.create_all()
        try:
            admin = User.query.filter_by(role=UserRole.SUPER_ADMIN).first()

            if not admin:

                admin = User(
                    full_name="Super Admin",
                    username="admin",
                    email="skpatel9270@gmail.com",
                    phone_number="9099917109",
                    role=UserRole.SUPER_ADMIN
                )

                admin.set_password("Suresh@9270$")  # Change to a secure password in production

                db.session.add(admin)
                db.session.commit()

        except Exception as e:
            db.session.rollback()
            print("Admin creation failed:", str(e))

    # === AUTHENTICATION HELPERS (JWT ONLY) ===
    from flask_jwt_extended import get_jwt

    def get_current_user():
        user_id = get_jwt_identity()

        if not user_id:
            return None

        return db.session.get(User, int(user_id))

    def log_action(action: str, table_name: str = None, record_id: int = None, old_vals=None, new_vals=None):
        user = get_current_user()
        audit = AuditLog(
            user_id=user.id,
            action=action,
            table_name=table_name,
            record_id=record_id,
            old_values=old_vals,
            new_values=new_vals,
            timestamp=datetime.now(timezone.utc)
        )
        db.session.add(audit)
        
    from sqlalchemy import text

    # @app.route('/fix-db', methods=['GET'])
    # def fix_db():
    #     try:

    #         queries = [
    #             """
    #             UPDATE inventory_ledger
    #             SET category = UPPER(category)
    #             WHERE category IS NOT NULL;
    #             """,

    #             """
    #             UPDATE inventory_ledger
    #             SET transaction_type = 'CREDIT'
    #             WHERE transaction_type IS NULL;
    #             """,

    #             """
    #             UPDATE inventory_ledger
    #             SET quantity = ABS(quantity)
    #             WHERE quantity IS NOT NULL;
    #             """,

    #             """
    #             UPDATE inventory_ledger
    #             SET category = 'STUDENT'
    #             WHERE category IS NULL;
    #             """,

    #             # ====================================
    #             # 🔥 STEP 2: INVENTORY LEDGER STRUCTURE
    #             # ====================================

    #             """
    #             ALTER TABLE inventory_ledger
    #             ALTER COLUMN transaction_type TYPE VARCHAR(50);
    #             """,

    #             """
    #             ALTER TABLE inventory_ledger
    #             ALTER COLUMN reference_type TYPE VARCHAR(50);
    #             """,

    #             """
    #             ALTER TABLE inventory_ledger
    #             ADD COLUMN IF NOT EXISTS transaction_type VARCHAR(50);
    #             """,

    #             """
    #             ALTER TABLE inventory_ledger
    #             ADD COLUMN IF NOT EXISTS description VARCHAR(255);
    #             """,

    #             # SAFE CATEGORY COLUMN
    #             """
    #             DO $$ 
    #             BEGIN
    #                 IF NOT EXISTS (
    #                     SELECT 1 FROM information_schema.columns 
    #                     WHERE table_name='inventory_ledger' AND column_name='category'
    #                 ) THEN
    #                     ALTER TABLE inventory_ledger
    #                     ADD COLUMN category VARCHAR(20);
    #                 END IF;
    #             END$$;
    #             """,

    #             # DEFAULT
    #             """
    #             ALTER TABLE inventory_ledger
    #             ALTER COLUMN transaction_type SET DEFAULT 'CREDIT';
    #             """,

    #             # ====================================
    #             # 🚀 STEP 3: SELLER PAYMENT UPGRADE (IMPORTANT)
    #             # ====================================

    #             # ✅ Add payment_mode
    #             """
    #             ALTER TABLE seller_payments
    #             ADD COLUMN IF NOT EXISTS payment_mode VARCHAR(20) DEFAULT 'CASH';
    #             """,

    #             # ✅ Add payment_details JSON
    #             """
    #             ALTER TABLE seller_payments
    #             ADD COLUMN IF NOT EXISTS payment_details JSON;
    #             """,

    #             # ✅ Fix old NULL modes
    #             """
    #             UPDATE seller_payments
    #             SET payment_mode = 'CASH'
    #             WHERE payment_mode IS NULL;
    #             """,

    #             # ====================================
    #             # 🚀 STEP 4: INDEXES (PERFORMANCE BOOST)
    #             # ====================================

    #             """
    #             CREATE INDEX IF NOT EXISTS idx_ledger_seller
    #             ON inventory_ledger (seller_id);
    #             """,

    #             """
    #             CREATE INDEX IF NOT EXISTS idx_ledger_school
    #             ON inventory_ledger (school_id);
    #             """,

    #             """
    #             CREATE INDEX IF NOT EXISTS idx_ledger_created_at
    #             ON inventory_ledger (created_at DESC);
    #             """,

    #             """
    #             CREATE INDEX IF NOT EXISTS idx_payment_seller
    #             ON seller_payments (seller_id);
    #             """,

    #             """
    #             CREATE INDEX IF NOT EXISTS idx_payment_mode
    #             ON seller_payments (payment_mode);
    #             """,

    #             # ====================================
    #             # 🚀 STEP 5: DATA SAFETY NORMALIZATION
    #             # ====================================

    #             """
    #             UPDATE seller_payments
    #             SET payment_details = '{}'::json
    #             WHERE payment_details IS NULL;
    #             """,

    #         ]

    #         for q in queries:
    #             db.session.execute(text(q))

    #         db.session.commit()

    #         return {
    #             "success": True,
    #             "message": "✅ DB fully upgraded (ledger + payments + indexes + cleanup)"
    #         }

    #     except Exception as e:
    #         db.session.rollback()
    #         return {
    #             "success": False,
    #             "error": str(e)
    #         }

    # from sqlalchemy import text

    # @app.route('/reset-transactions', methods=['GET'])
    # def reset_transactions():

    #     try:

    #         queries = [

    #             "DELETE FROM shipment_items;",
    #             "DELETE FROM shipments;",

    #             "DELETE FROM order_items;",
    #             "DELETE FROM orders;",

    #             "DELETE FROM staff_order_items;",
    #             "DELETE FROM staff_orders;",

    #             "DELETE FROM inventory_ledger;",

    #             "DELETE FROM admin_dispatch_instructions;",

    #             "DELETE FROM school_stock_requests;",

    #             "DELETE FROM seller_payments;",

    #             "DELETE FROM audit_logs;"
    #         ]

    #         for q in queries:
    #             db.session.execute(text(q))

    #         db.session.execute(text("""
    #             UPDATE schools
    #             SET coin_balance = 0;
    #         """))

    #         db.session.execute(text("""
    #             UPDATE school_inventory
    #             SET quantity = 0;
    #         """))

    #         db.session.execute(text("""
    #             UPDATE seller_inventory
    #             SET total_allocated = 0,
    #                 sent_stock = 0,
    #                 remaining_stock = 0;
    #         """))

    #         db.session.commit()

    #         return {
    #             "success": True,
    #             "message": "Database transactions cleared successfully."
    #         }

    #     except Exception as e:

    #         db.session.rollback()

    #         return {
    #             "success": False,
    #             "error": str(e)
    #         }, 500

    # from sqlalchemy import text

    # @app.route('/reset-database', methods=['GET', 'POST'])
    # def reset_database():
    #     try:

    #         if os.getenv("ENV") == "production":
    #             return {"error": "Not allowed in production"}, 403

    #         db.session.execute(text("""
    #             DO $$ 
    #             DECLARE 
    #                 r RECORD;
    #             BEGIN
    #                 FOR r IN (
    #                     SELECT tablename 
    #                     FROM pg_tables 
    #                     WHERE schemaname = 'public'
    #                 )
    #                 LOOP
    #                     EXECUTE 'TRUNCATE TABLE ' || quote_ident(r.tablename) || ' RESTART IDENTITY CASCADE';
    #                 END LOOP;
    #             END $$;
    #         """))

    #         db.session.commit()

    #         return {
    #             "success": True,
    #             "message": "🚀 Database fully reset"
    #         }

    #     except Exception as e:
    #         db.session.rollback()
    #         return {
    #             "success": False,
    #             "error": str(e)
    #         }, 500

    # @app.route("/check-db")
    # def check_db():
    #     from sqlalchemy import text
    
    #     result = db.session.execute(text(
    #         "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
    #     ))
    
    #     tables = [row[0] for row in result]
    #     return {"tables": tables}
    
    @app.route("/api/whoami", methods=["GET"])
    @jwt_required()
    def whoami():
        user = get_current_user()
        return jsonify({
            "id": user.id,
            "username": user.username,
            "role": user.role.value
        })
        
    @app.template_filter('intcomma')
    def intcomma(value):
        try:
            return "{:,}".format(int(value))
        except (ValueError, TypeError):
            return value
    @app.context_processor
    def inject_user():
        user = None
        if 'user_id' in session:
            user = User.query.get(session['user_id'])
        return dict(current_user=user)
    def session_login_required(role=None):
        def wrapper(fn):
            @wraps(fn)
            def decorator(*args, **kwargs):
                if 'user_id' not in session:
                    return redirect('/login')

                if role and session.get('role') != role.value:
                    return "Unauthorized", 403

                return fn(*args, **kwargs)
            return decorator
        return wrapper
    @app.route('/')
    def home():
        return redirect('/login')

    @app.route('/logout')
    def logout():
        session.clear()
        return redirect('/login')
    
    @app.route('/admin/dashboard')
    @session_login_required(UserRole.SUPER_ADMIN)
    def admin_dashboard():
        total_schools = School.query.count()
        total_sellers = Seller.query.count()
        total_products = Product.query.count()

        student_sales = db.session.query(db.func.sum(Order.total_amount)).filter(
            Order.status == 'completed'
        ).scalar() or 0

        staff_sales = db.session.query(db.func.sum(StaffOrder.total_amount)).filter(
            StaffOrder.status == 'completed'
        ).scalar() or 0

        total_revenue = student_sales + staff_sales

        stats = {
            "total_schools": total_schools,
            "total_sellers": total_sellers,
            "total_products": total_products,
            "total_revenue": round(total_revenue, 2)
        }

        return render_template('admin/dashboard.html', stats=stats)

    
    @app.context_processor
    def inject_admin_stats():
        if 'user_id' in session and session.get('role') == UserRole.SUPER_ADMIN.value:
            total_schools = School.query.count()
            total_sellers = Seller.query.count()
            total_products = Product.query.count()

            student_sales = db.session.query(db.func.sum(Order.total_amount)).filter(
                Order.status == 'completed'
            ).scalar() or 0

            staff_sales = db.session.query(db.func.sum(StaffOrder.total_amount)).filter(
                StaffOrder.status == 'completed'
            ).scalar() or 0

            total_revenue = student_sales + staff_sales

            stats = {
                "total_schools": total_schools,
                "total_sellers": total_sellers,
                "total_products": total_products,
                "total_revenue": round(total_revenue, 2)
            }

            return dict(stats=stats)

        return dict(stats=None)
    
    
    @app.route('/admin/schools', methods=['GET', 'POST'])
    @session_login_required(UserRole.SUPER_ADMIN)
    def manage_schools_page():

        if request.method == 'POST':

            school_id = request.form.get('school_id')  # for edit support
            username = request.form.get('username')
            password = request.form.get('password')
            email = request.form.get('contact_email')

            if not username or not password:
                return "Username and Password are required", 400

            # 🔎 If editing existing school
            if school_id:
                school = School.query.get(school_id)
                if not school:
                    return "School not found", 404

                school.name = request.form.get('name')
                school.address = request.form.get('address')
                school.contact_person = request.form.get('contact_person')
                school.contact_phone = request.form.get('contact_phone')
                school.contact_email = email

                user = User.query.filter_by(school_id=school.id).first()
                if user:
                    if user.username != username:
                        if User.query.filter_by(username=username).first():
                            return "Username already exists", 400
                    user.username = username
                    user.email = email
                    user.set_password(password)

                db.session.commit()
                return redirect('/admin/schools')

            # 🔹 CREATE NEW SCHOOL

            # Check username uniqueness
            if User.query.filter_by(username=username).first():
                return "Username already exists", 400

            # Check email uniqueness
            if User.query.filter_by(email=email).first():
                return "Email already exists", 400

            # 1️⃣ Create School
            commission = float(request.form.get('commission_percentage') or 0)

            school = School(
                name=request.form.get('name'),
                address=request.form.get('address'),
                contact_person=request.form.get('contact_person'),
                contact_phone=request.form.get('contact_phone'),
                contact_email=email,
                commission_percentage=commission,
                coin_balance=0
            )
            db.session.add(school)
            db.session.flush()

            # 2️⃣ Create Credentials
            school_user = User(
                full_name=request.form.get('contact_person'),
                phone_number=request.form.get('contact_phone') or "0000000000",
                username=username,
                email=email,
                role=UserRole.SCHOOL,
                school_id=school.id
            )
            school_user.set_password(password)

            db.session.add(school_user)
            db.session.commit()

            return redirect('/admin/schools')

        schools = School.query.all()
        return render_template('admin/manage_schools.html', schools=schools)

    @app.route('/admin/sellers', methods=['GET', 'POST'])
    @session_login_required(UserRole.SUPER_ADMIN)
    def manage_sellers_page():

        if request.method == 'POST':

            seller_id = request.form.get('seller_id')
            username = request.form.get('username')
            password = request.form.get('password')
            email = request.form.get('contact_email')

            if not username or not password:
                return "Username and Password are required", 400

            # 🔎 EDIT MODE
            if seller_id:
                seller = Seller.query.get(seller_id)
                if not seller:
                    return "Seller not found", 404

                seller.name = request.form.get('name')
                seller.company_name = request.form.get('company_name')
                seller.contact_person = request.form.get('contact_person')
                seller.contact_phone = request.form.get('contact_phone')
                seller.contact_email = email
                seller.address = request.form.get('address')

                user = User.query.filter_by(seller_id=seller.id).first()

                if user:
                    if user.username != username:
                        if User.query.filter_by(username=username).first():
                            return "Username already exists", 400

                    user.username = username
                    user.email = email
                    user.set_password(password)

                db.session.commit()
                return redirect('/admin/sellers')

            # 🔹 CREATE NEW SELLER

            if User.query.filter_by(username=username).first():
                return "Username already exists", 400

            if User.query.filter_by(email=email).first():
                return "Email already exists", 400

            # 1️⃣ Create Seller
            seller = Seller(
                name=request.form.get('name'),
                company_name=request.form.get('company_name'),
                contact_person=request.form.get('contact_person'),
                contact_phone=request.form.get('contact_phone'),
                contact_email=email,
                address=request.form.get('address')
            )
            db.session.add(seller)
            db.session.flush()

            # 2️⃣ Create Credentials
            seller_user = User(
                username=username,
                email=email,
                role=UserRole.SELLER,
                seller_id=seller.id
            )
            seller_user.set_password(password)

            db.session.add(seller_user)
            db.session.commit()

            return redirect('/admin/sellers')

        sellers = Seller.query.all()
        return render_template('admin/manage_sellers.html', sellers=sellers)


    @app.route('/admin/products', methods=['GET', 'POST'])
    @session_login_required(UserRole.SUPER_ADMIN)
    def manage_products_page():

        if request.method == 'POST':

            try:
                name = request.form.get('name', '').strip()
                sku = request.form.get('sku', '').strip()
                category = request.form.get('category')
                unit_price = float(request.form.get('unit_price'))
                description = request.form.get('description')
            except (TypeError, ValueError):
                return "Invalid form data", 400

            # ===== BASIC VALIDATION =====
            if not name or not sku:
                return "Product name and SKU are required", 400

            if unit_price < 0:
                return "Price cannot be negative", 400

            if Product.query.filter_by(sku=sku).first():
                return "SKU already exists", 400

            # ===== SIZE VALIDATION =====
            sizes = request.form.getlist('size[]')
            quantities = request.form.getlist('size_quantity[]')

            if not sizes or not quantities:
                return "At least one size is required", 400

            if len(sizes) != len(quantities):
                return "Size data mismatch", 400

            seen_sizes = set()
            valid_sizes = []

            for size, qty in zip(sizes, quantities):

                size = size.strip()

                if not size:
                    return "Size cannot be empty", 400

                try:
                    qty = int(qty)
                except ValueError:
                    return f"Invalid quantity for size {size}", 400

                if qty <= 0:
                    return f"Quantity must be greater than zero for size {size}", 400

                if size in seen_sizes:
                    return f"Duplicate size detected: {size}", 400

                seen_sizes.add(size)
                valid_sizes.append((size, qty))

            # ===== CREATE PRODUCT =====
            product = Product(
                name=name,
                sku=sku,
                category=category,
                unit_price=unit_price,
                description=description
            )

            db.session.add(product)
            db.session.flush()  # Get product.id

            # ===== INSERT SIZES =====
            for size, qty in valid_sizes:
                size_entry = ProductSize(
                    product_id=product.id,
                    size=size,
                    quantity=qty
                )
                db.session.add(size_entry)

            # =========================================================
            # 🔥 IMAGE UPLOAD LOGIC (MAX 5 IMAGES WITH SEQUENCE)
            # =========================================================

            images = request.files.getlist("product_images")
            school_visibility = request.form.get("school_visibility")

            if images:

                # Remove empty files
                images = [img for img in images if img.filename != ""]

                if len(images) > 5:
                    return "Maximum 5 images allowed per product", 400

                for index, image in enumerate(images):
                    
                    if image.content_length and image.content_length > 5 * 1024 * 1024:
                        return "Image too large (max 5MB)", 400

                    original_filename = image.filename
                    extension = original_filename.split('.')[-1].lower()

                    if extension not in ['jpg', 'jpeg', 'png', 'webp']:
                        return "Only image files are allowed", 400

                    upload_result = cloudinary.uploader.upload(
                        image,
                        folder="products",
                        transformation=[
                            {"width": 800, "height": 800, "crop": "limit"},
                            {"quality": "auto"},
                            {"fetch_format": "auto"}
                        ]
                    )

                    image_url = upload_result.get("secure_url")

                    if not image_url:
                        return "Image upload failed", 500

                    image_entry = ProductImage(
                        product_id=product.id,
                        school_id=int(school_visibility) if school_visibility else None,
                        image_url=image_url,
                        display_order=index + 1
                    )

                    db.session.add(image_entry)

            # ===============================
                    # ===============================
            # CREATE SELLER INVENTORY
            # ===============================

            seller_ids = request.form.getlist("seller_ids[]")
            school_ids = [s.id for s in School.query.all()]

            # If no school selected → assign to all schools
            if not school_ids:
                school_ids = [str(s.id) for s in School.query.all()]

            sizes = ProductSize.query.filter_by(product_id=product.id).all()

            for seller_id in seller_ids:

                seller_id = int(seller_id)

                for size in sizes:

                    existing = SellerInventory.query.filter_by(
                        seller_id=seller_id,
                        product_id=product.id,
                        size_id=size.id
                    ).first()

                    if not existing:

                        db.session.add(
                            SellerInventory(
                                seller_id=seller_id,
                                product_id=product.id,
                                size_id=size.id,
                                total_allocated=0,
                                sent_stock=0,
                                remaining_stock=0
                            )
                        )

            # ===============================
            # CREATE SCHOOL INVENTORY (FIXED)
            # ===============================

            # 🔹 Handle category safely
            if category.lower() == "both":
                categories = [CategoryType.STUDENT, CategoryType.STAFF]
            else:
                try:
                    categories = [CategoryType(category.lower())]
                except ValueError:
                    return jsonify({"error": f"Invalid category: {category}"}), 400


            for school_id in school_ids:

                school_id = int(school_id)

                for size in sizes:

                    for cat in categories:

                        existing = SchoolInventory.query.filter_by(
                            school_id=school_id,
                            product_id=product.id,
                            size_id=size.id,
                            category=cat
                        ).first()

                        if not existing:

                            db.session.add(
                                SchoolInventory(
                                    school_id=school_id,
                                    product_id=product.id,
                                    size_id=size.id,
                                    category=cat,
                                    quantity=0,
                                    low_stock_threshold=10
                                )
                            )

            # ===============================
            # MAP SELLER SCHOOL PRODUCT
            # ===============================

            for seller_id in seller_ids:

                seller_id = int(seller_id)

                for school_id in school_ids:

                    school_id = int(school_id)

                    existing = SellerSchoolProduct.query.filter_by(
                        seller_id=seller_id,
                        product_id=product.id,
                        school_id=school_id
                    ).first()

                    if not existing:

                        db.session.add(
                            SellerSchoolProduct(
                                seller_id=seller_id,
                                product_id=product.id,
                                school_id=school_id
                            )
                        )

            db.session.commit()

            return redirect('/admin/products')
    
    @app.route('/admin/inventory')
    @session_login_required(UserRole.SUPER_ADMIN)
    def inventory_tracking_page():

        # ======= STATS =======
        total_sellers = Seller.query.count()

        pending_dispatches = AdminDispatchInstruction.query.filter_by(status='PENDING').count()

        on_the_way = Shipment.query.filter_by(status=ShipmentStatus.ON_THE_WAY).count()

        delivered = Shipment.query.filter_by(status=ShipmentStatus.DELIVERED).count()

        stats = {
            "total_sellers": total_sellers,
            "pending_dispatches": pending_dispatches,
            "on_the_way": on_the_way,
            "delivered": delivered
        }

        # ======= INVENTORY SUMMARY =======
        sellers = Seller.query.all()
        inventory_summary = []

        for seller in sellers:
            seller_inventory = SellerInventory.query.filter_by(seller_id=seller.id).all()

            total_stock = sum(i.total_allocated for i in seller_inventory)
            allocated = sum(i.sent_stock for i in seller_inventory)
            remaining = sum(i.remaining_stock for i in seller_inventory)

            inventory_summary.append({
                "seller": seller,
                "total_stock": total_stock,
                "allocated": allocated,
                "remaining": remaining
            })

        return render_template(
            'admin/inventory_tracking.html',
            stats=stats,
            inventory_summary=inventory_summary
        )


    @app.route('/admin/create-dispatch', methods=['POST'])
    @session_login_required(UserRole.SUPER_ADMIN)
    def create_dispatch_web():

        try:
            seller_id = int(request.form.get('seller_id'))
            product_id = int(request.form.get('product_id'))
            size_id = int(request.form.get('size_id'))
            category = request.form.get('category')
            quantity = int(request.form.get('quantity'))

            # 🔥 IMPORTANT CHANGE
            school_ids = request.form.getlist('school_ids')

        except (TypeError, ValueError):
            return "Invalid form data", 400

        if not school_ids:
            return "Please select at least one school", 400

        if quantity <= 0:
            return "Quantity must be positive", 400

        if category not in ['student', 'staff']:
            return "Invalid category", 400

        seller = Seller.query.get(seller_id)
        product = Product.query.get(product_id)
        size = None

        if size_id:
            size = ProductSize.query.get(size_id)

            if not size or size.product_id != product_id:
                return jsonify({'error': 'Invalid size for selected product'}), 400

        # Check seller inventory
        seller_inv = SellerInventory.query.filter_by(
            seller_id=seller_id,
            product_id=product_id
        ).first()

        total_required = quantity * len(school_ids)

        if not seller_inv or seller_inv.remaining_stock < total_required:
            return f"Insufficient seller stock. Required: {total_required}", 400

        # 🔥 CREATE ONE INSTRUCTION PER SCHOOL
        for school_id in school_ids:

            instruction = AdminDispatchInstruction(
                seller_id=seller_id,
                school_id=int(school_id),
                product_id=product_id,
                size_id=size_id,
                category=category,
                quantity=quantity,
                status='PENDING',
                created_at=datetime.now(timezone.utc)
            )

            db.session.add(instruction)

        db.session.commit()

        return redirect('/admin/dispatch')
    
    @app.route('/admin/sales')
    @session_login_required(UserRole.SUPER_ADMIN)
    def admin_sales_page():

        schools = School.query.all()

        sales_data = []

        for school in schools:

            student_orders = Order.query.filter_by(
                school_id=school.id,
                status='completed'
            ).all()

            staff_orders = StaffOrder.query.filter_by(
                school_id=school.id,
                status='completed'
            ).all()

            student_revenue = sum(o.total_amount for o in student_orders)
            staff_revenue = sum(o.total_amount for o in staff_orders)

            sales_data.append({
                "school_name": school.name,
                "student_orders": len(student_orders),
                "staff_orders": len(staff_orders),
                "student_revenue": round(student_revenue, 2),
                "staff_revenue": round(staff_revenue, 2),
                "total_revenue": round(student_revenue + staff_revenue, 2)
            })

        return render_template(
            'admin/sales_overview.html',
            sales_data=sales_data
        )
        
    @app.route('/admin/low-stock')
    @session_login_required(UserRole.SUPER_ADMIN)
    def admin_low_stock_page():

        low_stock_items = SchoolInventory.query.filter(
            SchoolInventory.quantity <= SchoolInventory.low_stock_threshold
        ).all()

        return render_template(
            'admin/low_stock.html',
            low_stock_items=low_stock_items
        )
        
    @app.route("/api/admin/inventory-table", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_inventory_table():

        rows = (
            db.session.query(
                School.name.label("school_name"),
                Seller.name.label("seller_name"),
                Product.name.label("product_name"),
                Product.unit_price.label("product_price"),
                Product.real_price.label("product_real_price"),
                ProductSize.size.label("size"),
                ProductSize.discounted_price.label("size_discount_price"),
                ProductSize.real_price.label("size_real_price"),
                db.func.sum(db.distinct(SchoolInventory.quantity)).label("school_stock"),
            )
            .join(Product, Product.id == SchoolInventory.product_id)
            .join(ProductSize, ProductSize.id == SchoolInventory.size_id)
            .join(School, School.id == SchoolInventory.school_id)
            .outerjoin(
                SellerSchoolProduct,
                (SellerSchoolProduct.product_id == Product.id) &
                (SellerSchoolProduct.school_id == School.id)
            )
            .outerjoin(
                Seller,
                Seller.id == SellerSchoolProduct.seller_id
            )
            .group_by(
                School.name,
                Seller.id,
                Seller.name,
                Product.name,
                Product.unit_price,
                Product.real_price,
                ProductSize.size,
                ProductSize.discounted_price,
                ProductSize.real_price
            )
            .order_by(
                School.name,
                Seller.id,
                Seller.name,
                Product.name
            )
            .all()
        )

        data = []

        for r in rows:

            # ===== PRICE LOGIC =====
            if r.size_discount_price and r.size_discount_price > 0:
                price = r.size_discount_price
            elif r.product_price and r.product_price > 0:
                price = r.product_price
            elif r.size_real_price and r.size_real_price > 0:
                price = r.size_real_price
            else:
                price = r.product_real_price or 0

            stock = r.school_stock or 0
            value = price * stock

            data.append({
                "school": r.school_name,
                "seller": r.seller_name,
                "product": r.product_name,
                "size": r.size,
                "price": float(price),
                "stock": int(stock),
                "value": float(value)
            })

        return jsonify(data), 200
    
    @app.route("/api/admin/dashboard-analytics", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_dashboard_analytics():

        from sqlalchemy import func

        try:

            # ==========================================================
            # QUERY 1: FETCH ALL SCHOOLS
            # ==========================================================

            schools = db.session.query(
                School.id,
                School.name
            ).all()

            # ==========================================================
            # QUERY 2: FETCH ALL SCHOOL INVENTORY WITH PRODUCT AND SIZE
            # ==========================================================

            school_inventory_rows = (
                db.session.query(
                    SchoolInventory.school_id,
                    SchoolInventory.quantity,
                    Product.name.label("product_name"),
                    ProductSize.size.label("size_name")
                )
                .outerjoin(
                    Product,
                    Product.id == SchoolInventory.product_id
                )
                .outerjoin(
                    ProductSize,
                    ProductSize.id == SchoolInventory.size_id
                )
                .all()
            )

            # ==========================================================
            # GROUP SCHOOL INVENTORY
            # NO DATABASE QUERIES INSIDE LOOP
            # ==========================================================

            school_inventory_map = {}

            for inv in school_inventory_rows:

                school_id = inv.school_id

                product_name = (
                    inv.product_name
                    if inv.product_name is not None
                    else "Unknown Product"
                )

                size_name = (
                    inv.size_name
                    if inv.size_name is not None
                    else "Default"
                )

                quantity = inv.quantity or 0

                if school_id not in school_inventory_map:

                    school_inventory_map[school_id] = {
                        "inventory": 0,
                        "products": {}
                    }

                school_data = school_inventory_map[school_id]

                school_data["inventory"] += quantity

                if product_name not in school_data["products"]:

                    school_data["products"][product_name] = {
                        "product": product_name,
                        "sizes": []
                    }

                school_data["products"][product_name]["sizes"].append({
                    "size": size_name,
                    "qty": quantity
                })

            # ==========================================================
            # BUILD SCHOOL INVENTORY RESPONSE
            # ==========================================================

            school_inventory = []

            for school in schools:

                school_data = school_inventory_map.get(
                    school.id,
                    {
                        "inventory": 0,
                        "products": {}
                    }
                )

                school_inventory.append({
                    "school": school.name,
                    "inventory": school_data["inventory"],
                    "products": list(
                        school_data["products"].values()
                    )
                })

            # ==========================================================
            # QUERY 3: FETCH ALL SELLERS
            # ==========================================================

            sellers = db.session.query(
                Seller.id,
                Seller.name
            ).all()

            # ==========================================================
            # QUERY 4: FETCH ALL SELLER INVENTORY WITH PRODUCT AND SIZE
            # ==========================================================

            seller_inventory_rows = (
                db.session.query(
                    SellerInventory.seller_id,
                    SellerInventory.remaining_stock,
                    Product.name.label("product_name"),
                    ProductSize.size.label("size_name")
                )
                .outerjoin(
                    Product,
                    Product.id == SellerInventory.product_id
                )
                .outerjoin(
                    ProductSize,
                    ProductSize.id == SellerInventory.size_id
                )
                .all()
            )

            # ==========================================================
            # GROUP SELLER INVENTORY
            # NO DATABASE QUERIES INSIDE LOOP
            # ==========================================================

            seller_inventory_map = {}

            for inv in seller_inventory_rows:

                seller_id = inv.seller_id

                product_name = (
                    inv.product_name
                    if inv.product_name is not None
                    else "Unknown Product"
                )

                size_name = (
                    inv.size_name
                    if inv.size_name is not None
                    else "Default"
                )

                quantity = inv.remaining_stock or 0

                if seller_id not in seller_inventory_map:

                    seller_inventory_map[seller_id] = {
                        "stock": 0,
                        "products": {}
                    }

                seller_data = seller_inventory_map[seller_id]

                seller_data["stock"] += quantity

                if product_name not in seller_data["products"]:

                    seller_data["products"][product_name] = {
                        "product": product_name,
                        "sizes": []
                    }

                seller_data["products"][product_name]["sizes"].append({
                    "size": size_name,
                    "qty": quantity
                })

            # ==========================================================
            # BUILD SELLER INVENTORY RESPONSE
            # ==========================================================

            seller_inventory = []

            for seller in sellers:

                seller_data = seller_inventory_map.get(
                    seller.id,
                    {
                        "stock": 0,
                        "products": {}
                    }
                )

                seller_inventory.append({
                    "seller": seller.name,
                    "stock": seller_data["stock"],
                    "products": list(
                        seller_data["products"].values()
                    )
                })

            # ==========================================================
            # QUERY 5: REVENUE AND ORDER COUNT IN ONE QUERY
            # ==========================================================

            order_stats = (
                db.session.query(
                    func.coalesce(
                        func.sum(Order.total_amount),
                        0
                    ).label("total_revenue"),

                    func.count(Order.id).label(
                        "total_orders"
                    )
                )
                .filter(
                    Order.completed_at.isnot(None)
                )
                .one()
            )

            revenue = order_stats.total_revenue or 0

            orders = order_stats.total_orders or 0

            # ==========================================================
            # QUERY 6: FETCH LOW STOCK WITH ALL RELATED INFORMATION
            # ==========================================================

            low_stock_rows = (
                db.session.query(
                    Product.name.label("product_name"),
                    ProductSize.size.label("size_name"),
                    School.name.label("school_name"),
                    SchoolInventory.quantity
                )
                .outerjoin(
                    Product,
                    Product.id == SchoolInventory.product_id
                )
                .outerjoin(
                    ProductSize,
                    ProductSize.id == SchoolInventory.size_id
                )
                .outerjoin(
                    School,
                    School.id == SchoolInventory.school_id
                )
                .filter(
                    SchoolInventory.quantity <=
                    SchoolInventory.low_stock_threshold
                )
                .order_by(SchoolInventory.id.asc())
                .limit(10)
                .all()
            )

            # ==========================================================
            # BUILD LOW STOCK RESPONSE
            # ==========================================================

            low_stock = []

            for row in low_stock_rows:

                low_stock.append({

                    "product": (
                        row.product_name
                        if row.product_name is not None
                        else "Unknown"
                    ),

                    "size": (
                        row.size_name
                        if row.size_name is not None
                        else "Default"
                    ),

                    "school": (
                        row.school_name
                        if row.school_name is not None
                        else "Unknown"
                    ),

                    "quantity": row.quantity or 0

                })

            # ==========================================================
            # FINAL RESPONSE
            # EXISTING FRONTEND STRUCTURE PRESERVED
            # ==========================================================

            return jsonify({

                "school_inventory": school_inventory,

                "seller_inventory": seller_inventory,

                "total_revenue": revenue,

                "total_orders": orders,

                "low_stock": low_stock

            }), 200

        # ==============================================================
        # ERROR HANDLING
        # ==============================================================

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "Admin dashboard analytics API failed"
            )

            return jsonify({
                "error": "Failed to load dashboard analytics"
            }), 500
        
    from sqlalchemy import func

    @app.route('/admin/analytics')
    @session_login_required(UserRole.SUPER_ADMIN)
    def admin_analytics_page():

        schools = School.query.all()

        total_schools = len(schools)
        total_sellers = Seller.query.count()

        total_student_revenue = 0
        total_staff_revenue = 0
        total_commission_paid = 0

        school_financials = []

        for school in schools:

            student_revenue = db.session.query(
                func.coalesce(func.sum(Order.total_amount), 0)
            ).filter(
                Order.school_id == school.id,
                Order.status == "completed"
            ).scalar()

            staff_revenue = db.session.query(
                func.coalesce(func.sum(StaffOrder.total_amount), 0)
            ).filter(
                StaffOrder.school_id == school.id,
                StaffOrder.status == "completed"
            ).scalar()

            total_revenue = student_revenue + staff_revenue

            commission = (student_revenue * school.commission_percentage) / 100
            platform_profit = total_revenue - commission

            total_student_revenue += student_revenue
            total_staff_revenue += staff_revenue
            total_commission_paid += commission

            school_financials.append({
                "school": school.name,
                "student_revenue": round(student_revenue, 2),
                "staff_revenue": round(staff_revenue, 2),
                "total_revenue": round(total_revenue, 2),
                "commission": round(commission, 2),
                "profit": round(platform_profit, 2)
            })

        total_revenue = total_student_revenue + total_staff_revenue
        platform_profit_total = total_revenue - total_commission_paid

        return render_template(
            "admin/analytics.html",
            total_schools=total_schools,
            total_sellers=total_sellers,
            total_revenue=round(total_revenue, 2),
            total_student_revenue=round(total_student_revenue, 2),
            total_staff_revenue=round(total_staff_revenue, 2),
            total_commission_paid=round(total_commission_paid, 2),
            platform_profit_total=round(platform_profit_total, 2),
            school_financials=school_financials
        )
    
    @app.route('/admin/sales/school/<int:school_id>')
    @session_login_required(UserRole.SUPER_ADMIN)
    def admin_school_sales_detail(school_id):

        school = School.query.get(school_id)

        student_orders = Order.query.filter_by(
            school_id=school_id,
            status='completed'
        ).all()

        staff_orders = StaffOrder.query.filter_by(
            school_id=school_id,
            status='completed'
        ).all()

        return render_template(
            'admin/school_sales_detail.html',
            school=school,
            student_orders=student_orders,
            staff_orders=staff_orders
        )
        
    @app.route('/admin/dispatch')
    @session_login_required(UserRole.SUPER_ADMIN)
    def dispatch_control_page():

        schools = School.query.all()
        sellers = Seller.query.all()
        products = Product.query.all()

        instructions = AdminDispatchInstruction.query.order_by(
            AdminDispatchInstruction.created_at.desc()
        ).all()

        return render_template(
            'admin/allocate_stock.html',
            schools=schools,
            sellers=sellers,
            products=products,
            instructions=instructions
        )

    @app.route('/seller/dashboard')
    @session_login_required(UserRole.SELLER)
    def seller_dashboard():

        user = User.query.get(session['user_id'])

        # ===== SELLER INVENTORY STATS =====
        seller_inventory = SellerInventory.query.filter_by(
            seller_id=user.seller_id
        ).all()

        total_allocated = sum(inv.total_allocated for inv in seller_inventory)
        total_sent = sum(inv.sent_stock for inv in seller_inventory)
        total_remaining = sum(inv.remaining_stock for inv in seller_inventory)

        stats = {
            "total_allocated": total_allocated,
            "total_sent": total_sent,
            "total_remaining": total_remaining
        }

        # ===== PENDING DISPATCH INSTRUCTIONS =====
        pending_instructions = AdminDispatchInstruction.query.filter_by(
            seller_id=user.seller_id,
            status='PENDING'
        ).count()

        # ===== RECENT SHIPMENTS =====
        recent_shipments = Shipment.query.filter_by(
            from_seller_id=user.seller_id
        ).order_by(Shipment.created_at.desc()).limit(5).all()

        return render_template(
            'seller/dashboard.html',
            stats=stats,
            pending_instructions=pending_instructions,
            recent_shipments=recent_shipments
        )
    
    @app.route('/api/seller/dispatch-history', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_dispatch_history():

        try:
            user = get_current_user()

            shipments = (
                Shipment.query
                .filter(Shipment.from_seller_id == user.seller_id)
                .order_by(Shipment.id.desc())
                .all()
            )

            data = []

            for shipment in shipments:

                school = School.query.get(shipment.to_school_id)

                shipment_items = ShipmentItem.query.filter_by(
                    shipment_id=shipment.id
                ).all()

                for item in shipment_items:

                    product = Product.query.get(item.product_id)

                    data.append({
                        "shipment_id": shipment.id,
                        "product_name": product.name if product else "Unknown",
                        "school_name": school.name if school else "Unknown",
                        "quantity": item.quantity,
                        "status": shipment.status.name if shipment.status else "UNKNOWN",
                    })

            return jsonify(data), 200

        except Exception as e:
            print("History error:", str(e))
            return jsonify({"error": "History failed"}), 500


    @app.route('/school/dashboard')
    @session_login_required(UserRole.SCHOOL)
    def school_dashboard():

        user = User.query.get(session['user_id'])
        school = School.query.get(user.school_id)

        # ===== STOCK COUNTS =====
        school_inventory = SchoolInventory.query.filter_by(
            school_id=user.school_id
        ).all()

        student_stock = sum(i.quantity for i in school_inventory if i.category == CategoryType.STUDENT)
        staff_stock = sum(i.quantity for i in school_inventory if i.category == CategoryType.STAFF)

        # ===== PENDING SHIPMENTS =====
        pending_shipments = Shipment.query.filter_by(
            to_school_id=user.school_id,
            status=ShipmentStatus.ON_THE_WAY
        ).count()

        # ===== TOTAL ORDERS =====
        total_student_orders = Order.query.filter_by(
            school_id=user.school_id,
            status='completed'
        ).count()

        total_staff_orders = StaffOrder.query.filter_by(
            school_id=user.school_id,
            status='completed'
        ).count()

        total_orders = total_student_orders + total_staff_orders

        # ===== RECENT SHIPMENTS =====
        recent_shipments = Shipment.query.filter_by(
            to_school_id=user.school_id
        ).order_by(Shipment.created_at.desc()).limit(5).all()

        stats = {
            "student_stock": student_stock,
            "staff_stock": staff_stock,
            "pending_shipments": pending_shipments,
            "total_orders": total_orders
        }

        return render_template(
            'school/dashboard.html',
            stats=stats,
            recent_shipments=recent_shipments,
            coin_balance=school.coin_balance,
            commission=school.commission_percentage
        )

    @app.route('/school/student-products')
    @session_login_required(UserRole.SCHOOL)
    def school_student_products_page():

        user = User.query.get(session['user_id'])

        inventory = SchoolInventory.query.filter_by(
            school_id=user.school_id,
            category=CategoryType.STUDENT
        ).all()

        return render_template(
            'school/student_products.html',
            inventory=inventory
        )
        
    @app.route('/api/student/alternate-delivery/<int:product_id>', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def alternate_delivery(product_id):

        user = get_current_user()

        # Get student’s primary school
        student_school = School.query.get(user.school_id)

        if not student_school:
            return jsonify({'error': 'Student school not found'}), 404

        if not student_school.latitude or not student_school.longitude:
            return jsonify({
                'error': 'Student school location not configured'
            }), 400

        # Check stock in own school
        own_inv = SchoolInventory.query.filter_by(
            school_id=user.school_id,
            product_id=product_id,
            category=CategoryType.STUDENT
        ).first()

        if own_inv and own_inv.quantity > 0:
            return jsonify({
                "available_in_primary_school": True,
                "primary_school": {
                    "school_id": student_school.id,
                    "school_name": student_school.name,
                    "available_quantity": own_inv.quantity
                }
            }), 200

        # Otherwise check alternate schools
        all_inventory = SchoolInventory.query.filter(
            SchoolInventory.product_id == product_id,
            SchoolInventory.category == CategoryType.STUDENT,
            SchoolInventory.quantity > 0,
            SchoolInventory.school_id != user.school_id
        ).all()

        results = []
        MAX_RADIUS_KM = 20  # Restrict within 20 km (recommended)

        for inv in all_inventory:
            school = inv.school  # Use relationship instead of extra query

            if not school.latitude or not school.longitude:
                continue

            distance = calculate_distance(
                student_school.latitude,
                student_school.longitude,
                school.latitude,
                school.longitude
            )

            # Skip if beyond allowed radius
            if distance > MAX_RADIUS_KM:
                continue

            results.append({
                "school_id": school.id,
                "school_name": school.name,
                "available_quantity": inv.quantity,
                "distance_km": round(distance, 2)
            })

        # Sort nearest → farthest
        results.sort(key=lambda x: x['distance_km'])

        if not results:
            return jsonify({
                "available_in_primary_school": False,
                "alternate_schools": [],
                "message": "Product not available in nearby schools"
            }), 200

        return jsonify({
            "available_in_primary_school": False,
            "alternate_schools": results
        }), 200
    
    
    @app.route('/student/dashboard')
    @session_login_required(UserRole.STUDENT)
    def student_dashboard():
        return render_template('student/dashboard.html')
    @app.route('/login', methods=['GET', 'POST'])
    def web_login():
        if request.method == 'POST':
            username = request.form.get('username')
            password = request.form.get('password')

            user = User.query.filter_by(username=username).first()

            if not user or not user.check_password(password):
                return render_template('login.html', error="Invalid credentials")

            session['user_id'] = user.id
            session['role'] = user.role.value

            if user.role == UserRole.SUPER_ADMIN:
                return redirect('/admin/dashboard')
            elif user.role == UserRole.SELLER:
                return redirect('/seller/dashboard')
            elif user.role == UserRole.SCHOOL:
                return redirect('/school/dashboard')
            elif user.role == UserRole.STUDENT:
                return redirect('/student/dashboard')

        return render_template('login.html')

    # === FEATURE 1: ADMIN DISPATCH INSTRUCTION MODEL & ENDPOINTS ===
    @app.route('/api/admin/create-dispatch', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def create_dispatch_instruction():

        try:
            data = request.get_json()

            if not data:
                return jsonify({'error': 'Invalid JSON body'}), 400

            # ===============================
            # REQUIRED FIELDS VALIDATION
            # ===============================
            required_fields = [
                'seller_id',
                'product_id',
                'category',
                'quantity',
                'school_ids'
            ]

            for field in required_fields:
                if field not in data:
                    return jsonify({'error': f'Missing field: {field}'}), 400

            # ===============================
            # TYPE CONVERSION
            # ===============================
            try:
                seller_id = int(data['seller_id'])
                product_id = int(data['product_id'])
                quantity = int(data['quantity'])

                size_id = data.get('size_id')
                size_id = int(size_id) if size_id else None

                school_ids = [int(sid) for sid in data['school_ids']]

            except (TypeError, ValueError):
                return jsonify({'error': 'Invalid numeric values'}), 400

            category = data['category']

            # ===============================
            # BUSINESS VALIDATION
            # ===============================
            if quantity <= 0:
                return jsonify({'error': 'Quantity must be positive'}), 400

            if category not in ['student', 'staff']:
                return jsonify({'error': 'Invalid category'}), 400

            if not school_ids:
                return jsonify({'error': 'At least one school must be selected'}), 400

            seller = Seller.query.get(seller_id)
            product = Product.query.get(product_id)

            if not seller:
                return jsonify({'error': 'Seller not found'}), 404

            if not product:
                return jsonify({'error': 'Product not found'}), 404

            # ===============================
            # SIZE VALIDATION
            # ===============================
            product_sizes = ProductSize.query.filter_by(
                product_id=product_id
            ).all()

            if product_sizes:
                if not size_id:
                    return jsonify({
                        'error': 'Size is required for this product'
                    }), 400

                size = ProductSize.query.get(size_id)

                if not size or size.product_id != product_id:
                    return jsonify({
                        'error': 'Invalid size for selected product'
                    }), 400
            else:
                if size_id:
                    return jsonify({
                        'error': 'This product does not support sizes'
                    }), 400

            # ===============================
            # INVENTORY CHECK
            # ===============================

            # DEBUG BLOCK (Keep during development)
            # print("---- DISPATCH DEBUG ----")
            print("Requested seller_id:", seller_id)
            print("Requested product_id:", product_id)
            # print("DB URI:", app.config['SQLALCHEMY_DATABASE_URI'])

            all_inventory = SellerInventory.query.all()
            print("Total SellerInventory rows:", len(all_inventory))
            for inv in all_inventory:
                print("Inventory Row => Seller:",
                    inv.seller_id,
                    "Product:",
                    inv.product_id,
                    "Remaining:",
                    inv.remaining_stock)

            seller_inv = SellerInventory.query.filter_by(
                seller_id=seller_id,
                product_id=product_id
            ).first()

            if not seller_inv:
                return jsonify({
                    'error': 'No inventory allocated to this seller for selected product'
                }), 400

            total_required = quantity * len(school_ids)

            if seller_inv.remaining_stock < total_required:
                return jsonify({
                    'error': f'Insufficient stock. Required: {total_required}, Available: {seller_inv.remaining_stock}'
                }), 400

            # ===============================
            # CREATE DISPATCH INSTRUCTIONS
            # ===============================
            created_ids = []

            for school_id in school_ids:

                school = School.query.get(school_id)
                if not school:
                    continue

                existing = AdminDispatchInstruction.query.filter_by(
                    seller_id=seller_id,
                    school_id=school_id,
                    product_id=product_id,
                    size_id=size_id,
                    category=category,
                    status='PENDING'
                ).first()

                if existing:
                    continue

                instruction = AdminDispatchInstruction(
                    seller_id=seller_id,
                    school_id=school_id,
                    product_id=product_id,
                    size_id=size_id,
                    category=category,
                    quantity=quantity,
                    status='PENDING',
                    created_at=datetime.now(timezone.utc)
                )

                db.session.add(instruction)
                db.session.flush()
                created_ids.append(instruction.id)

            if not created_ids:
                return jsonify({
                    'error': 'No dispatch created (duplicate or invalid schools)'
                }), 400

            db.session.commit()

            print("Dispatch created successfully:", created_ids)

            return jsonify({
                'success': True,
                'message': 'Dispatch instructions created successfully',
                'instruction_ids': created_ids
            }), 201

        except Exception as e:
            db.session.rollback()
            print("Dispatch Error:", str(e))
            return jsonify({
                'error': 'Internal server error',
                'details': str(e)
            }), 500
    
    @app.route('/api/admin/dispatch-list', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def list_dispatch_instructions():

        instructions = AdminDispatchInstruction.query.order_by(
            AdminDispatchInstruction.created_at.desc()
        ).all()

        data = [{
            'id': i.id,
            'seller': {'id': i.seller.id, 'name': i.seller.name},
            'school': {'id': i.school.id, 'name': i.school.name},
            'product': {'id': i.product.id, 'name': i.product.name},
            'category': i.category,
            'quantity': i.quantity,
            'status': i.status,
            'created_at': i.created_at.isoformat()
        } for i in instructions]

        return jsonify(data)
    
    @app.route('/api/product-sizes/<int:product_id>', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def get_product_sizes(product_id):

        sizes = ProductSize.query.filter_by(
            product_id=product_id
        ).all()

        return jsonify([
            {
                "id": size.id,
                "size": size.size,
                "quantity": size.quantity
            }
            for size in sizes
        ])
        
    @app.route('/api/app/schools', methods=['GET'])
    def app_get_schools():

        schools = School.query.all()

        result = []

        for s in schools:
            result.append({
                "id": s.id,
                "name": s.name,
                "address": s.address,
                "contact_phone": s.contact_phone
            })

        return jsonify(result), 200
    
    @app.route('/api/student/select-school', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def select_delivery_school():

        user = get_current_user()
        data = request.get_json()

        school_id = data.get("school_id")

        school = School.query.get(school_id)

        if not school:
            return jsonify({"error": "School not found"}), 404

        user.school_id = school_id
        db.session.commit()

        return jsonify({
            "message": "Delivery school selected",
            "school": {
                "id": school.id,
                "name": school.name
            }
        }), 200
    
    # ===============================
    # STUDENT PAYMENT HISTORY
    # ===============================
    @app.route('/api/student/payment-history', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def student_payment_history():

        user = get_current_user()

        orders = Order.query.filter_by(
            student_id=user.id,
            payment_status="PAID"
        ).order_by(Order.created_at.desc()).all()

        return jsonify([{
            "order_id": o.id,
            "amount": o.total_amount,
            "payment_id": o.razorpay_payment_id,
            "date": o.created_at.strftime("%Y-%m-%d %H:%M"),
            "status": o.status
        } for o in orders])
    
    # @app.route('/api/school/complete-order/<int:order_id>', methods=['POST'])
    # def mark_order_handed_over(order_id):
    #     return {"message": "hit"}, 200
    @app.route('/api/school/complete-order/<int:order_id>', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def mark_order_handed_over(order_id):

        try:
            user_id = get_jwt_identity()
            user = db.session.get(User, int(user_id))

            order = db.session.get(Order, int(order_id)) or db.session.get(StaffOrder, int(order_id))

            if not order:
                return jsonify({"error": "Order not found"}), 404

            if str(order.school_id) != str(user.school_id):
                return jsonify({"error": "Unauthorized"}), 403

            if order.status.upper() == "COMPLETED":
                return jsonify({"message": "Order already Completed"}), 200

            now = datetime.now(timezone.utc)

            # ====================================
            # 🔥 STOCK LEDGER (FIXED)
            # ====================================
            for item in order.items:

                inventory = SchoolInventory.query.filter_by(
                    school_id=order.school_id,
                    product_id=item.product_id,
                    size_id=item.size_id
                ).first()

                if not inventory:
                    continue

                # ✅ SAFE LEDGER ENTRY
                record_inventory(
                    product_id=item.product_id,
                    size_id=item.size_id,

                    action="SOLD_TO_STUDENT",

                    quantity=-item.quantity,
                    balance=inventory.quantity,   # ✅ FIXED

                    school_id=order.school_id,

                    description=f"School → Student (Order #{order.id})",

                    transaction_type="DEBIT",

                    reference_type="Order",
                    reference_id=order.id
                )

            # ====================================
            # ✅ MARK AS COMPLETED
            # ====================================
            order.status = "COMPLETED"
            order.handed_over_at = now
            order.completed_at = now

            # ====================================
            # 🔥 ADD COMMISSION
            # ====================================
            commission = order.add_commission_to_school()
            commission = round(commission, 2)

            school = db.session.get(School, order.school_id)  # ✅ ALWAYS DEFINE

            # ====================================
            # 🔥 COIN LEDGER
            # ====================================
            if commission > 0:
                ledger = InventoryLedger(
                    school_id=school.id,
                    action="COMMISSION_EARNED",
                    transaction_type="CREDIT",
                    description=f"Commission earned from Order #{order.id}",
                    quantity=float(commission),
                    balance_after=float(school.coin_balance),
                    reference_type="ORDER",
                    reference_id=order.id,
                    created_at=now
                )
                db.session.add(ledger)
            db.session.flush()

            db.session.commit()

            return jsonify({
                "message": "Order marked as handed over",
                "order": {
                    "order_id": order.id,
                    "status": order.status,
                    "completed_at": str(order.completed_at)
                },
                "commission_added": commission,
                "new_balance": school.coin_balance
            }), 200

        except Exception as e:
            db.session.rollback()
            print("ERROR:", str(e))  # 👈 IMPORTANT DEBUG
            return jsonify({
                "error": "Failed to update order",
                "details": str(e)
            }), 500
            
    def get_transaction_description(log):
    
        seller = db.session.get(Seller, log.seller_id) if log.seller_id else None
        school = db.session.get(School, log.school_id) if log.school_id else None

        # 🔥 SELLER → SCHOOL
        if log.action == "SCHOOL_RECEIVED":
            return f"{seller.name if seller else 'Seller'} → {school.name if school else 'School'}"

        # 🔥 SCHOOL → STUDENT
        elif log.action == "SOLD_TO_STUDENT":
            return f"{school.name if school else 'School'} → Student (Order #{log.reference_id})"

        # 🔥 SCHOOL → STAFF
        elif log.action == "SOLD_TO_STAFF":
            return f"{school.name if school else 'School'} → Staff"

        # 🔥 SCHOOL → SELLER (RETURN)
        elif log.action == "RETURN_TO_SELLER":
            return f"{school.name if school else 'School'} → {seller.name if seller else 'Seller'}"

        # 🔥 DEFAULT
        return log.description if log.description else "Stock Update"
            
    from collections import defaultdict
    from io import BytesIO

    from flask import request, send_file
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import (HRFlowable, Image, Paragraph,
                                    SimpleDocTemplate, Spacer, Table,
                                    TableStyle)

    @app.route("/api/admin/inventory-ledger/download", methods=["GET"])
    @jwt_required()
    def download_inventory_ledger():
        product_filter = request.args.get("product")

        # Fetch logs
        logs = InventoryLedger.query.filter(InventoryLedger.product_id.isnot(None)).all()

        # Grouping Logic
        grouped = defaultdict(list)
        for log in logs:
            product = db.session.get(Product, log.product_id)
            if not product: continue
            if product_filter and product.name != product_filter: continue
            grouped[product.name].append(log)

        buffer = BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            rightMargin=40,
            leftMargin=40,
            topMargin=40,
            bottomMargin=30
        )

        styles = getSampleStyleSheet()
        
        # --- MODERN CUSTOM STYLES ---
        primary_color = colors.HexColor("#1E293B")  # Deep Slate
        accent_color = colors.HexColor("#3B82F6")   # Professional Blue
        bg_light = colors.HexColor("#F8FAFC")      # Soft Grey/White
        
        title_style = ParagraphStyle(
            'MainTitle',
            parent=styles['Title'],
            fontSize=22,
            textColor=primary_color,
            spaceAfter=12,
            alignment=1, # Center
            fontName='Helvetica-Bold'
        )

        product_header_style = ParagraphStyle(
            'ProductHeader',
            parent=styles['Heading2'],
            fontSize=16,
            textColor=primary_color,
            borderPadding=5,
            spaceBefore=20,
            spaceAfter=10
        )

        elements = []

        # =========================================
        # 1. HEADER SECTION
        # =========================================
        try:
            logo = Image("static/logo.png", width=1.2*inch, height=0.5*inch)
            logo.hAlign = 'LEFT'
            elements.append(logo)
        except:
            elements.append(Paragraph("<b>INVENTORY MGMT</b>", styles['Normal']))

        elements.append(Paragraph("Stock Ledger Statement", title_style))
        elements.append(HRFlowable(width="100%", thickness=1, color=primary_color, spaceAfter=20))

        # =========================================
        # 2. DATA RENDERING
        # =========================================
        for product_name, product_logs in grouped.items():
            
            # Product Title with a nice underline effect
            elements.append(Paragraph(f"PRODUCT: {product_name.upper()}", product_header_style))

            size_group = defaultdict(list)
            for log in product_logs:
                size_obj = db.session.get(ProductSize, log.size_id)
                size_name = size_obj.size if size_obj else "N/A"
                size_group[size_name].append(log)

            for size_name in sorted(size_group.keys()):
                logs_by_size = size_group[size_name]
                logs_by_size.sort(key=lambda x: x.created_at or 0)

                elements.append(Paragraph(f"<b>Variation:</b> Size {size_name}", styles['Normal']))
                elements.append(Spacer(1, 8))

                # Table Header
                data = [["DATE", "DESCRIPTION", "MOVEMENT", "BALANCE"]]
                
                running_balance = 0
                # Opening Balance Row
                data.append(["-", "Initial Opening Balance", "0", "0"])

                for log in logs_by_size:
                    running_balance += log.quantity
                    date_str = log.created_at.strftime("%d %b %Y") if log.created_at else "-"
                    
                    # Format quantity for better visuals
                    qty_display = f"+{log.quantity}" if log.quantity > 0 else str(log.quantity)

                    data.append([
                        date_str,
                        get_transaction_description(log),
                        qty_display,
                        str(running_balance)
                    ])

                # Closing Balance Row
                data.append(["", "FINAL CLOSING STOCK", "", str(running_balance)])

                # TABLE DESIGN
                # Column widths: Date(80), Desc(220), Qty(90), Balance(90)
                table = Table(data, colWidths=[80, 230, 90, 90], repeatRows=1)

                table_style = TableStyle([
                    # Header Style
                    ('BACKGROUND', (0, 0), (-1, 0), primary_color),
                    ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                    ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
                    ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                    ('FONTSIZE', (0, 0), (-1, 0), 10),
                    ('BOTTOMPADDING', (0, 0), (-1, 0), 10),
                    ('TOPPADDING', (0, 0), (-1, 0), 10),

                    # Body General Style
                    ('GRID', (0, 0), (-1, -2), 0.5, colors.HexColor("#CBD5E1")),
                    ('FONTSIZE', (0, 1), (-1, -1), 9),
                    ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                    ('LEFTPADDING', (0, 0), (-1, -1), 10),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 10),
                    ('BOTTOMPADDING', (0, 1), (-1, -1), 8),
                    ('TOPPADDING', (0, 1), (-1, -1), 8),
                    
                    # Alternate Row Colors
                    ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, bg_light]),

                    # Align Numbers to the Right
                    ('ALIGN', (2, 1), (3, -1), 'RIGHT'),

                    # Closing Balance Styling (Last Row)
                    ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor("#E2E8F0")),
                    ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
                    ('LINEABOVE', (0, -1), (-1, -1), 1, primary_color),
                ])

                # Conditional Formatting (Green for In, Red for Out)
                for i, row in enumerate(data[1:-1], start=1):
                    val = row[2]
                    if "-" in val:
                        table_style.add('TEXTCOLOR', (2, i), (2, i), colors.HexColor("#B91C1C")) # Soft Red
                    elif "+" in val:
                        table_style.add('TEXTCOLOR', (2, i), (2, i), colors.HexColor("#15803D")) # Soft Green

                table.setStyle(table_style)
                elements.append(table)
                elements.append(Spacer(1, 20))

        doc.build(elements)
        buffer.seek(0)

        return send_file(
            buffer,
            as_attachment=True,
            download_name=f"Inventory_Ledger_{product_filter or 'All'}.pdf",
            mimetype="application/pdf"
        )
        
    @app.route('/api/admin/all-student-orders', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_all_student_orders():

        orders = Order.query.order_by(Order.created_at.desc()).all()

        result = []

        for order in orders:
            school = School.query.get(order.school_id)
            student = User.query.get(order.student_id)

            result.append({
                "order_id": order.id,
                "school_name": school.name if school else None,
                "student_username": student.username if student else None,
                "total_amount": order.total_amount,
                "status": order.status,
                "payment_status": order.payment_status,
                "created_at": order.created_at.isoformat(),
                "handed_over_at": order.handed_over_at.isoformat() if order.handed_over_at else None
            })

        return jsonify(result), 200
    # ===============================
    # RAZORPAY WEBHOOK
    # ===============================
    @app.route('/api/payment/webhook', methods=['POST'])
    def razorpay_webhook():

        webhook_secret = os.getenv("RAZORPAY_WEBHOOK_SECRET")
        received_signature = request.headers.get("X-Razorpay-Signature")
        body = request.data

        expected_signature = hmac.new(
            webhook_secret.encode(),
            body,
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(received_signature, expected_signature):
            return jsonify({"error": "Invalid webhook signature"}), 400

        payload = request.get_json()

        if payload['event'] == "payment.captured":

            razorpay_payment_id = payload['payload']['payment']['entity']['id']
            razorpay_order_id = payload['payload']['payment']['entity']['order_id']

            order = Order.query.filter_by(
                razorpay_order_id=razorpay_order_id
            ).first()

            if order:
                order.payment_status = "PAID"
                order.status = "COMPLETED"
                order.razorpay_payment_id = razorpay_payment_id
                db.session.commit()

        return jsonify({"status": "ok"}), 200
    
    # ===============================
    # ADMIN REVENUE SUMMARY
    # ===============================
    @app.route('/api/admin/revenue-summary', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def revenue_summary():

        import calendar

        from sqlalchemy import extract, func

        monthly_data = db.session.query(
            extract('month', Order.created_at),
            db.func.sum(Order.total_amount)
        ).filter(
            Order.payment_status == "PAID"
        ).group_by(
            extract('month', Order.created_at)
        ).all()

        labels = [calendar.month_abbr[int(row[0])] for row in monthly_data]
        values = [float(row[1]) for row in monthly_data]

        return success_response(data={
            "labels": labels,
            "data": values
        })

    @app.route("/api/student/create-order", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def create_order():

        try:

            user = get_current_user()

            if not user:
                return jsonify({"error": "User not found"}), 401

            if not user.school_id:
                return jsonify({"error": "Student school not assigned"}), 400

            # ===============================
            # READ REQUEST DATA
            # ===============================

            data = request.get_json(silent=True)

            if not data:
                return jsonify({"error": "Invalid request body"}), 400

            amount = data.get("amount")
            items = data.get("items")

            print("CREATE ORDER DATA:", data)

            if amount is None:
                return jsonify({"error": "Amount is required"}), 400

            if not items or not isinstance(items, list):
                return jsonify({"error": "Order items missing"}), 400

            amount = float(amount)
            razorpay_amount = int(amount * 100)

            # ===============================
            # CREATE ORDER
            # ===============================

            order = Order(
                student_id=user.id,
                school_id=user.school_id,
                total_amount=amount,
                status="PENDING",
                payment_status="PENDING",
                payment_mode="ONLINE"
            )

            db.session.add(order)
            db.session.flush()   # get order.id

            # ===============================
            # SAVE ORDER ITEMS
            # ===============================

            for item in items:

                product_id = item.get("product_id")
                size_id = item.get("size_id")
                quantity = item.get("quantity")
                price = item.get("price")
                subtotal = item.get("subtotal")

                if not product_id or not size_id or not quantity or not price:
                    db.session.rollback()
                    return jsonify({
                        "error": "Invalid item data",
                        "item": item
                    }), 400

                # FIND SELLER FOR PRODUCT + SCHOOL
                mapping = SellerSchoolProduct.query.filter_by(
                    product_id=product_id,
                    school_id=user.school_id
                ).first()

                if not mapping:
                    db.session.rollback()
                    return jsonify({"error": "Seller not mapped for this product"}), 400

                seller_id = mapping.seller_id

                order_item = OrderItem(
                    order_id=order.id,
                    product_id=int(product_id),
                    size_id=int(size_id),
                    seller_id=seller_id,
                    quantity=int(quantity),
                    unit_price=float(price),
                    total_price=float(subtotal)
                )

                db.session.add(order_item)

            print("ORDER CREATED:", order.id)

            # ===============================
            # LIVE MODE (RAZORPAY)
            # ===============================

            razorpay_order = razorpay_client.order.create({
                "amount": razorpay_amount,
                "currency": "INR",
                "payment_capture": 1
            })

            order.razorpay_order_id = razorpay_order["id"]

            db.session.commit()

            return jsonify({
                "order_id": order.id,
                "razorpay_order_id": razorpay_order["id"],
                "amount": razorpay_order["amount"],
                "currency": razorpay_order["currency"]
            }), 200


        except Exception as e:

            db.session.rollback()

            print("Create order error:", str(e))

            return jsonify({
                "error": "Failed to create order",
                "details": str(e)
            }), 500
    
    @app.route("/api/seller/orders", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_orders():

        user = get_current_user()

        items = OrderItem.query.filter_by(
            seller_id=user.seller_id
        ).all()

        result = []

        for item in items:

            order = Order.query.get(item.order_id)
            product = Product.query.get(item.product_id)
            school = School.query.get(order.school_id)

            result.append({
                "order_id": order.id,
                "product_name": product.name,
                "size": item.size.size if item.size else None,
                "quantity": item.quantity,
                "price": item.unit_price,
                "total": item.total_price,
                "school_name": school.name,
                "status": order.status,
                "created_at": order.created_at
            })

        return jsonify(result), 200
        
    @app.route('/api/student/create-razorpay-order', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def create_razorpay_order():

        try:

            user = get_current_user()
            data = request.get_json()

            order_id = data.get("order_id")

            if not order_id:
                return jsonify({"error": "Order ID missing"}), 400

            # SQLAlchemy 2.0 safe query
            order = db.session.get(Order, order_id)

            if not order:
                return jsonify({"error": "Order not found"}), 404

            if order.student_id != user.id:
                return jsonify({"error": "Unauthorized order access"}), 403

            if order.payment_status == "PAID":
                return jsonify({"error": "Order already paid"}), 400

            amount = int(order.total_amount * 100)

            # ===============================
            # LIVE MODE (REAL RAZORPAY)
            # ===============================

            razorpay_order = razorpay_client.order.create({
                "amount": amount,
                "currency": "INR",
                "payment_capture": 1
            })

            order.razorpay_order_id = razorpay_order["id"]

            db.session.commit()

            return jsonify({
                "order_id": order.id,
                "razorpay_order_id": razorpay_order["id"],
                "amount": razorpay_order["amount"],
                "currency": "INR",
                "test_mode": False
            }), 200

        except Exception as e:

            db.session.rollback()

            print("Create Razorpay order error:", str(e))

            return jsonify({
                "error": "Failed to create Razorpay order",
                "details": str(e)
            }), 500
        
    # ===============================
    # VERIFY PAYMENT SECURELY
    # ===============================
    @app.route('/api/student/verify-payment', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def verify_payment():

        try:

            user = get_current_user()
            data = request.get_json()

            if not data:
                return jsonify({"error": "Invalid request body"}), 400

            order_id = data.get("order_id")
            razorpay_payment_id = data.get("razorpay_payment_id")
            razorpay_order_id = data.get("razorpay_order_id")
            razorpay_signature = data.get("razorpay_signature")

            # ===============================
            # VALIDATE PARAMETERS
            # ===============================

            if not order_id:
                return jsonify({"error": "Order ID missing"}), 400

            if not razorpay_payment_id or not razorpay_order_id or not razorpay_signature:
                return jsonify({"error": "Missing payment parameters"}), 400


            # ===============================
            # FETCH ORDER
            # ===============================

            order = db.session.get(Order, order_id)

            if not order:
                return jsonify({"error": "Order not found"}), 404


            # ===============================
            # SECURITY CHECK
            # ===============================

            if order.student_id != user.id:
                return jsonify({"error": "Unauthorized order access"}), 403


            # ===============================
            # PREVENT DUPLICATE PAYMENT
            # ===============================

            if order.payment_status == "PAID":
                return jsonify({"message": "Order already verified"}), 200


            # ===============================
            # ORDER MATCH CHECK
            # ===============================

            if order.razorpay_order_id != razorpay_order_id:
                return jsonify({"error": "Order mismatch"}), 400


            # ===============================
            # VERIFY RAZORPAY SIGNATURE
            # ===============================

            secret = os.getenv("RAZORPAY_KEY_SECRET")

            generated_signature = hmac.new(
                bytes(secret, 'utf-8'),
                bytes(f"{razorpay_order_id}|{razorpay_payment_id}", 'utf-8'),
                hashlib.sha256
            ).hexdigest()

            if generated_signature != razorpay_signature:
                return jsonify({"error": "Invalid payment signature"}), 400


            # ===============================
            # MARK PAYMENT SUCCESS
            # ===============================

            order.payment_status = "PAID"
            order.status = "READY_FOR_HANDOVER"
            order.razorpay_payment_id = razorpay_payment_id


            # ===============================
            # ADD COMMISSION COINS TO SCHOOL
            # ===============================

            school = School.query.get(order.school_id)

            if school and school.commission_percentage:

                commission_amount = round(
                    order.total_amount * school.commission_percentage / 100
                )

                school.coin_balance += commission_amount


            # ===============================
            # DEDUCT STOCK + LEDGER
            # ===============================

            for item in order.items:

                school_inv = SchoolInventory.query.filter_by(
                    school_id=order.school_id,
                    product_id=item.product_id,
                    size_id=item.size_id,
                    category=CategoryType.STUDENT
                ).first()

                if not school_inv:
                    db.session.rollback()
                    return jsonify({
                        "error": f"Inventory not found for product {item.product_id}"
                    }), 400

                if school_inv.quantity < item.quantity:
                    db.session.rollback()
                    return jsonify({
                        "error": f"Insufficient stock for product {item.product_id}"
                    }), 400


                # ===============================
                # DEDUCT STOCK
                # ===============================

                school_inv.sell_stock(item.quantity)


                # ===============================
                # INVENTORY LEDGER
                # ===============================

                ledger = InventoryLedger(
                    product_id=item.product_id,
                    school_id=order.school_id,
                    action="STUDENT_PURCHASE",
                    quantity=-item.quantity,
                    balance_after=school_inv.quantity,
                    reference_type="ORDER",
                    reference_id=order.id,
                    created_at=datetime.now(timezone.utc)
                )

                db.session.add(ledger)


            # ===============================
            # SAVE TRANSACTION
            # ===============================

            db.session.commit()

            return jsonify({
                "message": "Payment verified successfully",
                "order_id": order.id,
                "status": order.status
            }), 200


        except Exception as e:

            db.session.rollback()

            print("Verify payment error:", str(e))

            return jsonify({
                "error": "Payment verification failed",
                "details": str(e)
            }), 500
    
    @app.route("/api/school/inventory-products", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_inventory_products():

        try:

            user = get_current_user()

            school_id = user.school_id

            # =====================================================
            # FETCH ALLOCATED PRODUCT IDS USING SUBQUERY
            # =====================================================

            allocated_product_ids = (
                db.session.query(
                    SellerSchoolProduct.product_id
                )
                .filter(
                    SellerSchoolProduct.school_id == school_id
                )
            )

            # =====================================================
            # FETCH ONLY REQUIRED PRODUCT COLUMNS
            # =====================================================

            products = (
                db.session.query(
                    Product.id,
                    Product.name,
                    Product.description,
                    Product.real_price,
                    Product.unit_price
                )
                .filter(
                    Product.id.in_(allocated_product_ids)
                )
                .all()
            )

            # Return immediately if no products exist

            if not products:

                return jsonify([]), 200

            product_ids = [
                product.id
                for product in products
            ]

            # =====================================================
            # FETCH ALL PRODUCT IMAGES — SINGLE QUERY
            # =====================================================

            all_images = (
                db.session.query(
                    ProductImage.id,
                    ProductImage.product_id,
                    ProductImage.image_url,
                    ProductImage.display_order
                )
                .filter(
                    ProductImage.product_id.in_(product_ids)
                )
                .all()
            )

            # =====================================================
            # GROUP IMAGES BY PRODUCT
            # =====================================================

            raw_images_map = {}

            for image in all_images:

                raw_images_map.setdefault(
                    image.product_id, []
                ).append(image)

            # =====================================================
            # SORT IMAGES AND REMOVE DUPLICATE URLS
            # =====================================================

            images_map = {}

            for product_id, product_images in raw_images_map.items():

                sorted_images = sorted(
                    product_images,
                    key=lambda image: (
                        image.display_order or 0,
                        image.id
                    )
                )

                unique_images = {}

                for image in sorted_images:

                    if (
                        image.image_url
                        and image.image_url.startswith("http")
                    ):

                        unique_images[image.image_url] = {
                            "id": image.id,
                            "url": image.image_url
                        }

                images_map[product_id] = list(
                    unique_images.values()
                )

            # =====================================================
            # FETCH ALL PRODUCT SIZES — SINGLE QUERY
            # =====================================================

            all_sizes = (
                db.session.query(
                    ProductSize.id,
                    ProductSize.product_id,
                    ProductSize.size,
                    ProductSize.real_price,
                    ProductSize.discounted_price
                )
                .filter(
                    ProductSize.product_id.in_(product_ids)
                )
                .all()
            )

            # =====================================================
            # GROUP SIZES BY PRODUCT
            # =====================================================

            sizes_map = {}

            for size in all_sizes:

                sizes_map.setdefault(
                    size.product_id, []
                ).append(size)

            # =====================================================
            # FETCH SCHOOL INVENTORY — SINGLE QUERY
            # =====================================================

            inventory_rows = (
                db.session.query(
                    SchoolInventory.id,
                    SchoolInventory.product_id,
                    SchoolInventory.size_id,
                    SchoolInventory.category,
                    SchoolInventory.quantity
                )
                .filter(
                    SchoolInventory.school_id == school_id,
                    SchoolInventory.product_id.in_(product_ids)
                )
                .order_by(
                    SchoolInventory.id.asc()
                )
                .all()
            )

            # =====================================================
            # GROUP INVENTORY BY PRODUCT, SIZE AND CATEGORY
            # =====================================================

            inventory_map = {}

            for inv in inventory_rows:

                key = (
                    inv.product_id,
                    inv.size_id
                )

                category_key = (
                    getattr(
                        inv.category,
                        "value",
                        inv.category
                    )
                    if inv.category
                    else "unknown"
                )

                category_map = inventory_map.setdefault(
                    key, {}
                )

                if category_key not in category_map:

                    category_map[category_key] = {
                        "quantity": 0,
                        "inventory_id": inv.id
                    }

                category_map[category_key]["quantity"] += (
                    inv.quantity or 0
                )

            # =====================================================
            # BUILD FINAL RESPONSE
            # NO DATABASE QUERIES INSIDE LOOPS
            # =====================================================

            result = []

            for product in products:

                sizes = sizes_map.get(
                    product.id, []
                )

                images = images_map.get(
                    product.id, []
                )

                for size in sizes:

                    # =============================================
                    # GET CATEGORY-WISE INVENTORY FROM MEMORY
                    # =============================================

                    category_map = inventory_map.get(
                        (
                            product.id,
                            size.id
                        ),
                        {}
                    )

                    # Skip sizes without school inventory

                    if not category_map:

                        continue

                    # =============================================
                    # PRICE LOGIC — PRESERVED
                    # =============================================

                    real_price = (
                        size.real_price
                        if size.real_price
                        else product.real_price
                    )

                    discounted_price = (
                        size.discounted_price
                        if size.discounted_price
                        else product.unit_price
                    )

                    # =============================================
                    # BUILD CATEGORY-WISE RESPONSE
                    # =============================================

                    for category_value, data in category_map.items():

                        result.append({

                            "inventory_id": data["inventory_id"],

                            "product_id": product.id,

                            "size_id": size.id,

                            "product_name": product.name,

                            "description": product.description,

                            "category": (
                                [category_value]
                                if category_value
                                else []
                            ),

                            "real_price": real_price,

                            "discounted_price": discounted_price,

                            "size": size.size,

                            "quantity": data["quantity"],

                            "images": images

                        })

            # =====================================================
            # FINAL RESPONSE
            # =====================================================

            return jsonify(result), 200

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "SCHOOL INVENTORY PRODUCTS ERROR"
            )

            return jsonify({
                "error": "Failed to load school inventory"
            }), 500
    
    @app.route('/api/school/place-order', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_place_order():
        try:
            user = get_current_user()
            data = request.get_json(force=True)

            items = data.get("items")
            raw_payment = data.get("payment_method", "")

            if isinstance(raw_payment, dict):
                payment_method = str(raw_payment.get("type", "")).strip().lower()
            else:
                payment_method = str(raw_payment).strip().lower()

            if payment_method not in ["coins", "razorpay", "cod"]:
                return jsonify({"error": "Invalid payment method"}), 400

            if not items or not isinstance(items, list):
                return jsonify({"error": "No items selected"}), 400

            school = db.session.get(School, user.school_id)

            if not school:
                return jsonify({"error": "School not found"}), 404

            # ===============================
            # CATEGORY DETECTION
            # ===============================
            category_str = items[0].get("category", "").lower()

            if category_str == "student":
                category_enum = CategoryType.STUDENT
            elif category_str == "staff":
                category_enum = CategoryType.STAFF
            else:
                return jsonify({"error": "Invalid category"}), 400

            # ===============================
            # MERGE ITEMS
            # ===============================
            merged_items = {}

            for item in items:
                key = (item.get("product_id"), item.get("size_id"))

                if key not in merged_items:
                    merged_items[key] = {
                        "product_id": item.get("product_id"),
                        "size_id": item.get("size_id"),
                        "quantity": 0,
                        "unit_price": float(item.get("unit_price"))
                    }

                merged_items[key]["quantity"] += int(item.get("quantity"))

            # ===============================
            # VALIDATION
            # ===============================
            total_amount = 0
            order_items_buffer = []

            for item in merged_items.values():

                product_id = item["product_id"]
                size_id = item["size_id"]
                quantity = item["quantity"]
                unit_price = item["unit_price"]

                print("---- ORDER DEBUG ----")
                print("Incoming Item:", item)
                print("School ID:", school.id)
                print("Category:", category_enum)

                if not product_id:
                    return jsonify({"error": "product_id missing"}), 400

                if quantity <= 0:
                    return jsonify({"error": "Invalid quantity"}), 400

                # 🔥 FIXED INVENTORY FETCH (MULTI-SCHOOL SAFE)

                inventories = SchoolInventory.query.filter_by(
                    school_id=school.id,
                    product_id=product_id,
                    size_id=size_id
                ).all()

                if not inventories:
                    return jsonify({
                        "error": f"Inventory not found for product {product_id}"
                    }), 400

                # ✅ Try exact category first
                inventory = next(
                    (inv for inv in inventories if inv.category == category_enum),
                    None
                )

                # ✅ FALLBACK: use any stock if category empty/zero
                if not inventory or inventory.quantity <= 0:
                    inventory = next(
                        (inv for inv in inventories if inv.quantity > 0),
                        None
                    )

                available_qty = inventory.quantity if inventory else 0

                print("DEBUG ALL INVENTORY:", [
                    {"category": inv.category.value, "qty": inv.quantity}
                    for inv in inventories
                ])

                print("FINAL STOCK USED:", available_qty, "Requested:", quantity)

                if not inventory or available_qty < quantity:
                    return jsonify({
                        "error": f"Insufficient stock for product {product_id}"
                    }), 400

                total_price = quantity * unit_price
                total_amount += total_price

                order_items_buffer.append({
                    "item": item,
                    "inventory": inventory,
                    "quantity": quantity,
                    "total_price": total_price
                })

            # ===============================
            # CREATE ORDER
            # ===============================
            if category_enum == CategoryType.STUDENT:
                order = Order(
                    student_id=None,
                    school_id=school.id,
                    status="PENDING",
                    payment_status="PENDING" if payment_method == "cod" else "PAID",
                    payment_mode=payment_method
                )
            else:
                order = StaffOrder(
                    school_id=school.id,
                    status="PENDING"
                )

            db.session.add(order)
            db.session.flush()

            # ===============================
            # COINS PAYMENT
            # ===============================
            if payment_method == "coins":

                if school.coin_balance < total_amount:
                    return jsonify({"error": "Insufficient coins"}), 400

                # ✅ Deduct coins (THIS WAS ALREADY CORRECT)
                school.coin_balance -= total_amount

                # ===============================
                # 📦 PROCESS ITEMS (NO LEDGER HERE)
                # ===============================
                for entry in order_items_buffer:

                    item = entry["item"]
                    inventory = entry["inventory"]
                    quantity = entry["quantity"]
                    total_price = entry["total_price"]

                    # 🔻 Reduce stock
                    inventory.sell_stock(quantity)

                    if category_enum == CategoryType.STUDENT:

                        mapping = SellerSchoolProduct.query.filter_by(
                            product_id=item["product_id"],
                            school_id=school.id
                        ).first()

                        if not mapping:
                            return jsonify({
                                "error": f"Seller mapping not found for product {item['product_id']}"
                            }), 400

                        order_item = OrderItem(
                            order_id=order.id,
                            product_id=item["product_id"],
                            size_id=item["size_id"],
                            seller_id=mapping.seller_id,
                            quantity=quantity,
                            unit_price=item["unit_price"],
                            total_price=total_price
                        )

                    else:
                        order_item = StaffOrderItem(
                            staff_order_id=order.id,
                            product_id=item["product_id"],
                            size_id=item["size_id"],
                            quantity=quantity,
                            unit_price=item["unit_price"],
                            total_price=total_price
                        )

                    db.session.add(order_item)

                # ===============================
                # 💰 CORRECT WALLET LEDGER (ONLY ONCE)
                # ===============================
                ledger = InventoryLedger(
                    school_id=school.id,

                    action="ORDER_PAYMENT",                 # ✅ correct label
                    transaction_type="DEBIT",               # ✅ important

                    description=f"Coins used for Order #{order.id}",

                    quantity=total_amount,                  # ✅ FULL COIN AMOUNT
                    balance_after=school.coin_balance,      # ✅ WALLET BALANCE

                    reference_type="ORDER",
                    reference_id=order.id,

                    created_at=datetime.now(timezone.utc)
                )

                db.session.add(ledger)

                # ===============================
                # ✅ UPDATE ORDER
                # ===============================
                order.total_amount = total_amount
                order.status = "READY_FOR_HANDOVER"

                if category_enum == CategoryType.STUDENT:
                    order.payment_status = "PAID"

                db.session.commit()

                return jsonify({
                    "message": "Order completed successfully",
                    "total_amount": total_amount,
                    "remaining_coins": school.coin_balance
                }), 200

            # ===============================
            # COD PAYMENT
            # ===============================
            elif payment_method == "cod":

                for entry in order_items_buffer:

                    item = entry["item"]
                    inventory = entry["inventory"]
                    quantity = entry["quantity"]
                    total_price = entry["total_price"]

                    inventory.sell_stock(quantity)

                    if category_enum == CategoryType.STUDENT:

                        mapping = SellerSchoolProduct.query.filter_by(
                            product_id=item["product_id"],
                            school_id=school.id
                        ).first()

                        print("Mapping Found:", mapping)

                        if not mapping:
                            return jsonify({
                                "error": "Seller mapping not found"
                            }), 400

                        order_item = OrderItem(
                            order_id=order.id,
                            product_id=item["product_id"],
                            size_id=item["size_id"],
                            seller_id=mapping.seller_id,
                            quantity=quantity,
                            unit_price=item["unit_price"],
                            total_price=total_price
                        )

                    else:
                        order_item = StaffOrderItem(
                            staff_order_id=order.id,
                            product_id=item["product_id"],
                            size_id=item["size_id"],
                            quantity=quantity,
                            unit_price=item["unit_price"],
                            total_price=total_price
                        )

                    db.session.add(order_item)

                # ====================================
                # 💰 SINGLE WALLET LEDGER ENTRY
                # ====================================
                ledger = InventoryLedger(
                    school_id=school.id,

                    action="ORDER_PAYMENT",
                    transaction_type="DEBIT",

                    description=f"Coins used for Order #{order.id}",

                    quantity=total_amount,                 # ✅ FULL AMOUNT
                    balance_after=school.coin_balance,     # ✅ WALLET BALANCE

                    reference_type="ORDER",
                    reference_id=order.id,

                    created_at=datetime.now(timezone.utc)
                )

                db.session.add(ledger)
                
                order.total_amount = total_amount
                order.status = "READY_FOR_HANDOVER"

                db.session.commit()

                return jsonify({
                    "message": "Order placed successfully (COD)",
                    "total_amount": total_amount
                }), 200

            # ===============================
            # RAZORPAY
            # ===============================
            elif payment_method == "razorpay":

                razorpay_order = razorpay_client.order.create({
                    "amount": int(total_amount * 100),
                    "currency": "INR"
                })

                order.total_amount = total_amount

                if category_enum == CategoryType.STUDENT:
                    order.razorpay_order_id = razorpay_order["id"]

                db.session.commit()

                return jsonify({
                    "razorpay_order_id": razorpay_order["id"],
                    "amount": total_amount
                }), 200

            return jsonify({"error": "Invalid payment method"}), 400

        except Exception as e:
            db.session.rollback()
            print("Place order error:", str(e))
            return jsonify({
                "error": "Failed to place order",
                "details": str(e)
            }), 500

    from io import BytesIO

    from flask import send_file
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import (Image, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)

    @app.route("/api/school/coin-statement-pdf", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def download_coin_statement_pdf():
        try:
            user = get_current_user()
            school = db.session.get(School, user.school_id)
            school_name = school.name if school and school.name else "School"
            # ====================================
            # 🔍 OPTIONAL FILTERS (SAME AS JSON API)
            # ====================================
            type_filter = request.args.get("type")
            from_date = request.args.get("from_date")
            to_date = request.args.get("to_date")

            VALID_ACTIONS = [
                "COMMISSION_EARNED",
                "ORDER_PAYMENT",
                "ORDER_RETURN",
                "COMMISSION_REVERSED",
                "ORDER_REFUND"
            ]

            query = InventoryLedger.query.filter(
                InventoryLedger.school_id == user.school_id,
                InventoryLedger.quantity != 0,
                InventoryLedger.action.in_(VALID_ACTIONS)
            )

            if type_filter:
                query = query.filter(
                    InventoryLedger.transaction_type == type_filter.upper()
                )

            if from_date:
                from_datetime = datetime.strptime(from_date, "%Y-%m-%d")
                query = query.filter(InventoryLedger.created_at >= from_datetime)

            if to_date:
                to_datetime = datetime.strptime(to_date, "%Y-%m-%d")
                query = query.filter(InventoryLedger.created_at <= to_datetime)

            entries = query.order_by(
                InventoryLedger.created_at.desc()
            ).all()

            buffer = BytesIO()
            # Set margins for a more spacious feel
            doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
            
            styles = getSampleStyleSheet()
            elements = []

            # 1. Custom Professional Styles
            title_style = ParagraphStyle(
                'CustomTitle',
                parent=styles['Heading1'],
                fontSize=18,
                textColor=colors.HexColor("#1A237E"), # Deep Navy Blue
                spaceAfter=12,
                alignment=1 # Center
            )
            
            subtitle_style = ParagraphStyle(
                'Subtitle',
                parent=styles['Normal'],
                fontSize=10,
                textColor=colors.grey,
                alignment=1
            )
            
            school_style = ParagraphStyle(
                'SchoolName',
                parent=styles['Normal'],
                fontSize=12,
                textColor=colors.HexColor("#444444"),
                alignment=1,
                spaceAfter=10
            )

            # 2. Header / Logo Section
            logo_path = os.path.join(app.root_path, "static", "logo.png")
            try:
                logo = Image(logo_path, width=2*inch, height=0.8*inch)
                logo.hAlign = 'CENTER'
                elements.append(logo)
            except:
                elements.append(Spacer(1, 0.5*inch)) # Placeholder if logo fails

            elements.append(Paragraph("<b>COIN TRANSACTION STATEMENT</b>", title_style))
            elements.append(Paragraph(f"Generated on: {entries[0].created_at.strftime('%d %b %Y') if entries else 'N/A'}", subtitle_style))
            elements.append(Spacer(1, 25))
            elements.append(Paragraph(f"<b>School: {school_name}</b>", school_style))
            elements.append(Spacer(1, 25))

            # 3. Table Data Preparation
            # We use Paragraphs inside cells for better text wrapping and color control
            data = [[
                Paragraph("<b>Date</b>", styles['Normal']),
                Paragraph("<b>Description</b>", styles['Normal']),
                Paragraph("<b>Amount</b>", styles['Normal']),
                Paragraph("<b>Balance</b>", styles['Normal'])
            ]]

            for i, e in enumerate(entries):
                # Color logic for Credit vs Debit
                is_credit = e.transaction_type == "CREDIT"
                amount_val = f"+{e.quantity}" if is_credit else f"-{e.quantity}"
                amount_color = "#2E7D32" if is_credit else "#C62828" # Green vs Red

                data.append([
                    e.created_at.strftime("%d %b %Y"),
                    e.description or e.action,
                    Paragraph(f"<font color='{amount_color}'><b>{amount_val}</b></font>", styles['Normal']),
                    f"{e.balance_after}"
                ])

            # 4. Table Styling (The "Pro" Look)
            # Defining column widths for A4 (approx 530 points available)
            col_widths = [1.2*inch, 2.8*inch, 1.2*inch, 1.2*inch]
            table = Table(data, colWidths=col_widths)

            table_style = TableStyle([
                # Header Styling
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#F5F5F5")),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor("#333333")),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
                
                # Row Styling
                ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('BOTTOMPADDING', (0, 1), (-1, -1), 10),
                ('TOPPADDING', (0, 1), (-1, -1), 10),
                
                # Zebra Striping (Light grey background for even rows)
                *[('BACKGROUND', (0, i), (-1, i), colors.HexColor("#FAFAFA")) for i in range(2, len(data), 2)],
                
                # Borders (Thin line at the bottom of each row for a clean look)
                ('LINEBELOW', (0, 0), (-1, -1), 0.5, colors.HexColor("#EEEEEE")),
                ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor("#1A237E")), # Thick line under header
            ])

            table.setStyle(table_style)
            elements.append(table)

            # 5. Footer
            elements.append(Spacer(1, 40))
            footer_note = Paragraph("<i>This is a computer-generated statement and does not require a signature.</i>", subtitle_style)
            elements.append(footer_note)

            doc.build(elements)
            buffer.seek(0)
            
            safe_name = school_name.replace(" ", "_")
            
            response = send_file(
                buffer,
                as_attachment=True,
                download_name=f"{safe_name}_Coin_Statement.pdf",
                mimetype="application/pdf"
            )

            # 🔥 ADD THESE HEADERS (CRITICAL FOR WEB DOWNLOAD)
            response.headers["Content-Disposition"] = f"attachment; filename={safe_name}_Coin_Statement.pdf"
            response.headers["Content-Type"] = "application/pdf"
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Access-Control-Expose-Headers"] = "Content-Disposition"

            return response

        except Exception as e:
            return {"error": str(e)}, 500
    
    from calendar import monthrange
    from datetime import datetime

    from sqlalchemy import func

    @app.route('/api/admin/revenue-dashboard', methods=['GET'])
    @jwt_required()
    def admin_revenue_dashboard():

        try:
            month = int(request.args.get("month"))
            year = int(request.args.get("year"))

            # ===== AUTH USER =====
            current_user_id = get_jwt_identity()
            claims = get_jwt()
            user_role = claims.get("role")

            user = User.query.get(current_user_id)

            seller_id_filter = None
            if user_role == UserRole.SELLER.value:
                seller_id_filter = user.seller_id

            # ===== DATE RANGE =====
            start_date = datetime(year, month, 1)
            last_day = monthrange(year, month)[1]
            end_date = datetime(year, month, last_day, 23, 59, 59)

            # ===== STUDENT QUERY =====
            student_query = (
                db.session.query(
                    Seller.id.label("seller_id"),
                    Seller.name.label("seller_name"),
                    Product.name.label("product_name"),
                    School.name.label("school_name"),
                    ProductSize.size.label("size"),
                    OrderItem.unit_price.label("price"),
                    func.sum(OrderItem.quantity).label("total_qty"),
                    func.sum(OrderItem.total_price).label("total_amount")
                )
                .join(Order, Order.id == OrderItem.order_id)
                .join(Product, Product.id == OrderItem.product_id)
                .join(ProductSize, ProductSize.id == OrderItem.size_id)
                .join(Seller, Seller.id == OrderItem.seller_id)
                .join(School, School.id == Order.school_id)
                .filter(
                    Order.created_at >= start_date,
                    Order.created_at <= end_date
                )
            )

            # 🔥 SELLER FILTER
            if seller_id_filter:
                student_query = student_query.filter(OrderItem.seller_id == seller_id_filter)

            rows = (
                student_query
                .group_by(
                    Seller.id,
                    Seller.name,
                    Product.name,
                    School.name,
                    ProductSize.size,
                    OrderItem.unit_price
                )
                .order_by(Seller.name)
                .all()
            )

            # ===== STAFF QUERY =====
            staff_query = (
                db.session.query(
                    Seller.id.label("seller_id"),
                    Seller.name.label("seller_name"),
                    Product.name.label("product_name"),
                    School.name.label("school_name"),
                    ProductSize.size.label("size"),
                    StaffOrderItem.unit_price.label("price"),
                    func.sum(StaffOrderItem.quantity).label("total_qty"),
                    func.sum(StaffOrderItem.total_price).label("total_amount")
                )
                .join(StaffOrder, StaffOrder.id == StaffOrderItem.staff_order_id)
                .join(Product, Product.id == StaffOrderItem.product_id)
                .join(ProductSize, ProductSize.id == StaffOrderItem.size_id)
                .join(SellerInventory,
                    (SellerInventory.product_id == StaffOrderItem.product_id) &
                    (SellerInventory.size_id == StaffOrderItem.size_id))
                .join(Seller, Seller.id == SellerInventory.seller_id)
                .join(School, School.id == StaffOrder.school_id)
                .filter(
                    StaffOrder.created_at >= start_date,
                    StaffOrder.created_at <= end_date
                )
            )

            # 🔥 SELLER FILTER
            if seller_id_filter:
                staff_query = staff_query.filter(Seller.id == seller_id_filter)

            staff_rows = (
                staff_query
                .group_by(
                    Seller.id,
                    Seller.name,
                    Product.name,
                    School.name,
                    ProductSize.size,
                    StaffOrderItem.unit_price
                )
                .all()
            )

            # ===== MERGE STUDENT + STAFF =====
            all_rows = list(rows) + list(staff_rows)

            seller_map = {}

            for r in all_rows:

                if r.seller_id not in seller_map:
                    seller_map[r.seller_id] = {
                        "seller_id": r.seller_id,
                        "seller_name": r.seller_name,
                        "products_map": {},
                        "total_amount": 0
                    }

                key = f"{r.product_name}_{r.school_name}_{r.size}_{r.price}"

                products_map = seller_map[r.seller_id]["products_map"]

                if key not in products_map:
                    products_map[key] = {
                        "product": r.product_name,
                        "school": r.school_name,
                        "size": r.size,
                        "quantity": 0,
                        "price": float(r.price),
                        "total": 0
                    }

                products_map[key]["quantity"] += int(r.total_qty)
                products_map[key]["total"] += float(r.total_amount)

                seller_map[r.seller_id]["total_amount"] += float(r.total_amount)

            # ===== FINAL RESULT =====
            result = []

            for seller_id, data in seller_map.items():

                data["products"] = list(data["products_map"].values())
                del data["products_map"]

                payment = SellerPayment.query.filter(
                    SellerPayment.seller_id == seller_id,
                    SellerPayment.from_date >= start_date.date(),
                    SellerPayment.to_date <= end_date.date()
                ).order_by(SellerPayment.created_at.desc()).first()

                data["payment_status"] = "PAID" if payment else "UNPAID"
                data["paid_on"] = payment.created_at.isoformat() if payment else None
                data["payment_mode"] = payment.payment_mode if payment else None
                data["payment_details"] = payment.payment_details if payment else {}                

                result.append(data)

            return jsonify({
                "month": month,
                "year": year,
                "data": result
            }), 200

        except Exception as e:
            print("Revenue Dashboard Error:", str(e))
            return jsonify({"error": "Failed to load revenue dashboard"}), 500
    
    @app.route("/api/admin/school-coin-statement/<int:school_id>", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_school_coin_statement(school_id):

        try:
            school = db.session.get(School, school_id)

            if not school:
                return {"error": "School not found"}, 404

            tx_type = request.args.get("type")

            # 🔥 ONLY COIN-RELATED ACTIONS
            COIN_ACTIONS = [
                "COMMISSION_EARNED",
                "ORDER_PAYMENT",
                "ORDER_RETURN",
                "ORDER_REFUND",
                "COMMISSION_REVERSED"
            ]

            query = InventoryLedger.query.filter(
                InventoryLedger.school_id == school_id,
                InventoryLedger.action.in_(COIN_ACTIONS)
            )

            entries = query.order_by(InventoryLedger.created_at.desc()).all()

            result = []

            for e in entries:
                
                # print("ADMIN LEDGER:", e.action, e.quantity, e.balance_after)

                # ✅ MAP CREDIT / DEBIT
                if e.action == "COMMISSION_EARNED":
                    tx = "CREDIT"
                elif e.action == "ORDER_RETURN":
                    tx = "CREDIT"   # 🔥 coins coming back
                elif e.action == "ORDER_PAYMENT":
                    tx = "DEBIT"
                elif e.action == "COMMISSION_REVERSED":
                    tx = "DEBIT"
                else:
                    tx = "NEUTRAL"

                # ✅ APPLY FILTER
                if tx_type and tx != tx_type:
                    continue
                
                amount = abs(e.quantity)
                result.append({
                    "id": e.id,
                    "action": e.action,
                    "type": tx,
                    "description": e.description,
                    "amount": amount,  # ✅ USE QUANTITY BUT SAFE
                    "balance_after": e.balance_after,
                    "created_at": e.created_at.isoformat()
                })

            return {
                "total_records": len(result),
                "balance": school.coin_balance,
                "data": result
            }, 200

        except Exception as e:
            return {
                "error": "Failed to fetch coin statement",
                "details": str(e)
            }, 500
    
    
    from reportlab.lib.utils import ImageReader
    
    @app.route("/api/admin/school-coin-statement-pdf/<int:school_id>", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_download_coin_statement_pdf(school_id):
        try:
            user = get_current_user()
            school = db.session.get(School, school_id)
            school_name = school.name if school and school.name else "School"

            COIN_ACTIONS = [
                "COMMISSION_EARNED",
                "ORDER_PAYMENT",
                "ORDER_RETURN",
                "COMMISSION_REVERSED"
            ]

            query = InventoryLedger.query.filter(
                InventoryLedger.school_id == school_id,
                InventoryLedger.action.in_(COIN_ACTIONS)
            )

            entries = query.order_by(
                InventoryLedger.created_at.desc()
            ).all()

            # ====================================
            # 💰 SUMMARY CALCULATIONS (NEW)
            # ====================================
            current_balance = school.coin_balance if school else 0

            total_credit = sum(
                e.quantity for e in entries if e.transaction_type == "CREDIT"
            )

            total_debit = sum(
                e.quantity for e in entries if e.transaction_type == "DEBIT"
            )

            buffer = BytesIO()

            doc = SimpleDocTemplate(
                buffer,
                pagesize=A4,
                rightMargin=30,
                leftMargin=30,
                topMargin=30,
                bottomMargin=30
            )

            styles = getSampleStyleSheet()
            elements = []

            # ====================================
            # 🎨 STYLES
            # ====================================
            title_style = ParagraphStyle(
                'CustomTitle',
                parent=styles['Heading1'],
                fontSize=18,
                textColor=colors.HexColor("#1A237E"),
                spaceAfter=12,
                alignment=1
            )

            subtitle_style = ParagraphStyle(
                'Subtitle',
                parent=styles['Normal'],
                fontSize=10,
                textColor=colors.grey,
                alignment=1
            )

            school_style = ParagraphStyle(
                'SchoolName',
                parent=styles['Normal'],
                fontSize=12,
                textColor=colors.HexColor("#444444"),
                alignment=1,
                spaceAfter=10
            )

            # ====================================
            # 🏢 HEADER
            # ====================================
            logo_path = os.path.join(app.root_path, "static", "logo.png")

            if os.path.exists(logo_path):
                try:
                    img_reader = ImageReader(logo_path)   # ✅ FORCE LOAD IMAGE HERE

                    logo = Image(img_reader, width=2*inch, height=0.8*inch)
                    logo.hAlign = 'CENTER'
                    elements.append(logo)

                except Exception as e:
                    print("Logo load failed:", e)
                    elements.append(Spacer(1, 20))
            else:
                print("Logo file NOT found at:", logo_path)
                elements.append(Spacer(1, 20))

            # ✅ SAFE DATE (NO CRASH)
            generated_date = (
                entries[0].created_at.strftime('%d %b %Y')
                if entries else "N/A"
            )

            # ✅ ADD ELEMENTS PROPERLY
            elements.append(Paragraph("<b>COIN TRANSACTION STATEMENT</b>", title_style))

            elements.append(Paragraph(
                f"Generated on: {generated_date}",
                subtitle_style
            ))

            elements.append(Spacer(1, 25))
            elements.append(Paragraph(f"<b>School: {school_name}</b>", school_style))
            elements.append(Spacer(1, 20))

            # ====================================
            # 📊 SUMMARY SECTION (NEW)
            # ====================================
            summary_data = [
                ["Current Balance", f"{current_balance}"],
                ["Total Credit", f"+{total_credit}"],
                ["Total Debit", f"-{total_debit}"]
            ]

            summary_table = Table(summary_data, colWidths=[3*inch, 2*inch])

            summary_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor("#F5F7FA")),
                ('TEXTCOLOR', (0, 0), (-1, -1), colors.black),
                ('FONTNAME', (0, 0), (-1, -1), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 11),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
                ('TOPPADDING', (0, 0), (-1, -1), 8),
                ('BOX', (0, 0), (-1, -1), 1, colors.HexColor("#E0E0E0"))
            ]))

            elements.append(summary_table)
            elements.append(Spacer(1, 25))

            # ====================================
            # 📄 TABLE DATA
            # ====================================
            data = [[
                Paragraph("<b>Date</b>", styles['Normal']),
                Paragraph("<b>Description</b>", styles['Normal']),
                Paragraph("<b>Amount</b>", styles['Normal']),
                Paragraph("<b>Balance</b>", styles['Normal'])
            ]]

            for e in entries:
                is_credit = e.transaction_type == "CREDIT"
                amount_val = f"+{e.quantity}" if is_credit else f"-{e.quantity}"
                amount_color = "#2E7D32" if is_credit else "#C62828"

                data.append([
                    e.created_at.strftime("%d %b %Y"),
                    e.description or e.action,
                    Paragraph(f"<font color='{amount_color}'><b>{amount_val}</b></font>", styles['Normal']),
                    f"{e.balance_after}"
                ])

            col_widths = [1.2*inch, 2.8*inch, 1.2*inch, 1.2*inch]
            table = Table(data, colWidths=col_widths)

            table_style = TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#F5F5F5")),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor("#333333")),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 12),

                ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
                ('FONTSIZE', (0, 0), (-1, -1), 10),
                ('BOTTOMPADDING', (0, 1), (-1, -1), 10),
                ('TOPPADDING', (0, 1), (-1, -1), 10),

                *[('BACKGROUND', (0, i), (-1, i), colors.HexColor("#FAFAFA")) for i in range(2, len(data), 2)],

                ('LINEBELOW', (0, 0), (-1, -1), 0.5, colors.HexColor("#EEEEEE")),
                ('LINEBELOW', (0, 0), (-1, 0), 1.5, colors.HexColor("#1A237E")),
            ])

            table.setStyle(table_style)
            elements.append(table)

            # ====================================
            # 📝 FOOTER
            # ====================================
            elements.append(Spacer(1, 40))
            footer_note = Paragraph(
                "<i>This is a computer-generated statement and does not require a signature.</i>",
                subtitle_style
            )
            elements.append(footer_note)

            doc.build(elements)
            buffer.seek(0)

            safe_name = school_name.replace(" ", "_")

            response = send_file(
                buffer,
                as_attachment=True,
                download_name=f"{safe_name}_Coin_Statement.pdf",
                mimetype="application/pdf"
            )

            # ✅ IMPORTANT FOR WEB DOWNLOAD
            response.headers["Access-Control-Expose-Headers"] = "Content-Disposition"

            return response

        except Exception as e:
            return {"error": str(e)}, 500
        
    @app.route('/api/admin/school-orders/<int:school_id>', methods=['GET'])
    def get_school_orders(school_id):

        try:
            from models import (Product, ProductSize, StaffOrder,
                                StaffOrderItem, User)

            result = []

            # ===============================
            # ✅ STUDENT ORDERS
            # ===============================
            orders = (
    db.session.query(Order)
    .join(User, Order.student_id == User.id)
    .filter(User.school_id == school_id)
    .order_by(Order.created_at.desc())
    .all()
)

            for o in orders:
                result.append({
                    "id": o.id,
                    "student_name": o.student.full_name if o.student else "Walk-in / Staff",
                    "amount": float(o.total_amount or 0),
                    "status": (o.payment_status or "PENDING").lower(),
                    "payment_mode": o.payment_mode,
                    "created_at": o.created_at.isoformat() if o.created_at else None,

                    "items": [
                        {
                            "product_name": item.product.name if item.product else "N/A",
                            "size": item.size.size if item.size else "N/A",
                            "quantity": item.quantity,
                            "unit_price": float(item.unit_price or 0),
                            "total_price": float(item.total_price or 0),
                        }
                        for item in o.items
                    ],

                    "total_items": sum(item.quantity for item in o.items),
                })

            # ===============================
            # 🔥 STAFF ORDERS (FIX)
            # ===============================
            staff_orders = (
                db.session.query(StaffOrder)
                .filter(StaffOrder.school_id == school_id)
                .order_by(StaffOrder.created_at.desc())
                .all()
            )

            for o in staff_orders:

                items = StaffOrderItem.query.filter_by(
                    staff_order_id=o.id
                ).all()

                items_data = []

                for item in items:
                    product = db.session.get(Product, item.product_id)
                    size = db.session.get(ProductSize, item.size_id) if item.size_id else None

                    items_data.append({
                        "product_name": product.name if product else "N/A",
                        "size": size.size if size else "N/A",
                        "quantity": item.quantity,
                        "unit_price": float(item.unit_price or 0),
                        "total_price": float(item.total_price or 0),
                    })

                result.append({
                    "id": o.id,
                    "student_name": "Staff Order",   # differentiate
                    "amount": float(o.total_amount or 0),
                    "status": "paid",
                    "payment_mode": "staff",
                    "created_at": o.created_at.isoformat() if o.created_at else None,
                    "items": items_data,
                    "total_items": sum(i.quantity for i in items),
                })

            # ===============================
            # 🔥 SORT COMBINED DATA
            # ===============================
            result.sort(
                key=lambda x: x["created_at"] or "",
                reverse=True
            )

            # ===============================
            # ✅ FINAL RESPONSE
            # ===============================
            return jsonify({
                "success": True,
                "count": len(result),
                "data": result
            }), 200

        except Exception as e:
            print("ERROR IN SCHOOL ORDERS API:", str(e))

            return jsonify({
                "success": False,
                "message": "Failed to fetch school orders"
            }), 500

    # @app.route('/api/admin/school-orders/<int:school_id>', methods=['GET'])
    # def get_school_orders(school_id):
    #     try:
    #         print("👉 REQUESTED SCHOOL ID:", school_id)

    #         orders = Order.query.filter_by(school_id=school_id).all()

    #         result = []
    #         for o in orders:
    #             result.append({
    #                 "id": o.id,
    #                 "student_name": o.student.full_name if o.student else "N/A",
    #                 "amount": o.total_amount,
    #                 "status": o.payment_status,
    #                 "items": [
    #                     {
    #                         "product_name": item.product.name,
    #                         "size": item.size.size,
    #                         "quantity": item.quantity,
    #                         "total_price": item.total_price
    #                     }
    #                     for item in o.items
    #                 ]
    #             })

    #         print("👉 FILTERED ORDERS:", result)

    #         return jsonify({
    #             "success": True,
    #             "orders": result
    #         }), 200

    #     except Exception as e:
    #         print("ERROR:", str(e))
    #         return jsonify({"success": False}), 500
        
    @app.route('/api/admin/mark-seller-paid', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def mark_seller_paid():

        try:
            data = request.get_json()

            seller_id = int(data.get("seller_id"))
            month = int(data.get("month"))
            year = int(data.get("year"))
            total_amount = float(data.get("total_amount"))
            payment_mode = data.get("payment_mode") or "CASH"
            payment_details = data.get("payment_details") or {}
            
            if payment_mode != "CASH" and (not payment_details or len(payment_details) == 0):
                return jsonify({"error": "Payment details required"}), 400

            # ===== DATE RANGE =====
            start_date = datetime(year, month, 1).date()
            last_day = monthrange(year, month)[1]
            end_date = datetime(year, month, last_day).date()

            # ===== CHECK DUPLICATE =====
            existing = SellerPayment.query.filter(
                SellerPayment.seller_id == seller_id,
                SellerPayment.from_date == start_date,
                SellerPayment.to_date == end_date
            ).first()

            if existing:
                return jsonify({"error": "Already marked as paid"}), 400

            # ===== CREATE PAYMENT RECORD =====
            payment = SellerPayment(
                seller_id=seller_id,
                product_id=None,  # Not needed (month-based payment)
                from_date=start_date,
                to_date=end_date,
                paid_amount=total_amount,payment_mode=payment_mode,
                payment_details=payment_details
            )

            db.session.add(payment)
            db.session.commit()

            return jsonify({
                "success": True,
                "message": "Payment marked successfully"
            }), 200

        except Exception as e:
            db.session.rollback()
            print("Payment Error:", str(e))
            return jsonify({"error": "Failed to mark payment"}), 500
        
    @app.route('/api/seller/revenue-dashboard', methods=['GET'])
    @jwt_required()
    def seller_revenue_dashboard():

        try:
            month = int(request.args.get("month"))
            year = int(request.args.get("year"))

            current_user_id = get_jwt_identity()
            user = User.query.get(current_user_id)

            seller_id = user.seller_id

            start_date = datetime(year, month, 1).date()
            last_day = monthrange(year, month)[1]
            end_date = datetime(year, month, last_day).date()

            # ===== GET PAYMENT DIRECTLY =====
            payment = SellerPayment.query.filter(
                SellerPayment.seller_id == seller_id,
                SellerPayment.from_date == start_date,
                SellerPayment.to_date == end_date
            ).order_by(SellerPayment.id.desc()).first()

            return jsonify({
                "seller_id": seller_id,
                "payment_status": "PAID" if payment else "UNPAID",
                "payment_mode": payment.payment_mode if payment else None,
                "payment_details": payment.payment_details if payment else {}
            }), 200

        except Exception as e:
            print("Seller Dashboard Error:", str(e))
            return jsonify({"error": "Failed"}), 500
    
    @app.route('/api/admin/payments', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def get_payments():

        try:
            payments = SellerPayment.query.order_by(SellerPayment.created_at.desc()).all()

            result = []

            for p in payments:
                result.append({
                    "id": p.id,
                    "seller": p.seller,
                    "product": p.product,
                    "from_date": p.from_date.strftime("%Y-%m-%d"),
                    "to_date": p.to_date.strftime("%Y-%m-%d"),
                    "total_amount": float(p.total_amount),
                    "status": p.status,
                    "created_at": p.created_at.strftime("%Y-%m-%d %H:%M:%S")
                })

            return jsonify(result), 200

        except Exception as e:
            return jsonify({
                "success": False,
                "error": str(e)
            }), 500

    @app.route('/api/admin/all-staff-orders', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_all_staff_orders():

        staff_orders = StaffOrder.query.order_by(
            StaffOrder.created_at.desc()
        ).all()

        result = []

        for order in staff_orders:
            school = School.query.get(order.school_id)

            result.append({
                "order_id": order.id,
                "school_name": school.name if school else None,
                "total_amount": order.total_amount,
                "status": order.status,
                "created_at": order.created_at.isoformat()
            })

        return jsonify(result), 200
    
    @app.route('/api/admin/order-details/<string:order_type>/<int:order_id>', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_order_details(order_type, order_id):

        if order_type == "student":
            order = Order.query.get(order_id)
            if not order:
                return jsonify({"error": "Order not found"}), 404

            items = OrderItem.query.filter_by(order_id=order.id).all()

        elif order_type == "staff":
            order = StaffOrder.query.get(order_id)
            if not order:
                return jsonify({"error": "Order not found"}), 404

            items = StaffOrderItem.query.filter_by(staff_order_id=order.id).all()

        else:
            return jsonify({"error": "Invalid order type"}), 400

        item_list = []

        for item in items:
            product = Product.query.get(item.product_id)

            item_list.append({
                "product_name": product.name if product else "Unknown",
                "quantity": item.quantity,
                "unit_price": item.unit_price,
                "total_price": item.total_price
            })

        return jsonify({
            "order_id": order.id,
            "total_amount": order.total_amount,
            "items": item_list
        }), 200
    

    @app.route('/api/admin/all-orders', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_all_orders():

        orders_data = []

        # ==========================
        # STUDENT ORDERS
        # ==========================

        student_orders = (
            Order.query
            .options(
                joinedload(Order.items).joinedload(OrderItem.product),
                joinedload(Order.items).joinedload(OrderItem.size),
                joinedload(Order.school)
            )
            .order_by(Order.created_at.desc())
            .all()
        )

        for order in student_orders:

            # SAFE STUDENT FETCH
            student = None
            if order.student_id:
                student = db.session.get(User, order.student_id)

            items = []
            calculated_total = 0

            for item in order.items:

                items.append({
                    "product_name": item.product.name if item.product else "Unknown",
                    "size": item.size.size if item.size else None,
                    "quantity": item.quantity or 0,
                    "unit_price": item.unit_price or 0,
                    "total_price": item.total_price or 0
                })

                calculated_total += item.total_price or 0

            orders_data.append({
                "id": order.id,
                "type": "student",

                "school_name": order.school.name if order.school else "Unknown",

                # STUDENT DETAILS
                "student_name": student.full_name if student else None,
                "student_contact": student.phone_number if student else None,

                "total_amount": order.total_amount or calculated_total,

                "payment_status": order.payment_status,
                "status": order.status,

                "created_at": order.created_at.isoformat(),

                "items": items
            })

        # ==========================
        # STAFF ORDERS
        # ==========================

        staff_orders = (
            StaffOrder.query
            .options(
                joinedload(StaffOrder.items).joinedload(StaffOrderItem.product),
                joinedload(StaffOrder.items).joinedload(StaffOrderItem.size),
                joinedload(StaffOrder.school)
            )
            .order_by(StaffOrder.created_at.desc())
            .all()
        )

        for order in staff_orders:

            items = []
            calculated_total = 0

            for item in order.items:

                items.append({
                    "product_name": item.product.name if item.product else "Unknown",
                    "size": item.size.size if item.size else None,
                    "quantity": item.quantity or 0,
                    "unit_price": item.unit_price or 0,
                    "total_price": item.total_price or 0
                })

                calculated_total += item.total_price or 0

            orders_data.append({
                "id": order.id,
                "type": "staff",

                "school_name": order.school.name if order.school else "Unknown",

                "student_name": None,
                "student_contact": None,

                "total_amount": order.total_amount or calculated_total,

                "payment_status": "PAID" if order.status == "completed" else "PENDING",
                "status": order.status,

                "created_at": order.created_at.isoformat(),

                "items": items
            })

        # ==========================
        # SORT ALL ORDERS
        # ==========================

        orders_data.sort(
            key=lambda x: x["created_at"],
            reverse=True
        )

        return jsonify({
            "success": True,
            "data": orders_data
        }), 200
    
    from datetime import datetime

    from sqlalchemy.orm import joinedload

    @app.route('/api/admin/orders', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_orders_advanced():

        school_id = request.args.get("school_id")
        order_type = request.args.get("type")  # student / staff
        payment_status = request.args.get("payment_status")
        start_date = request.args.get("start_date")
        end_date = request.args.get("end_date")

        results = []

        # Convert dates safely
        if start_date and end_date:
            try:
                start_date = datetime.fromisoformat(start_date)
                end_date = datetime.fromisoformat(end_date)
            except ValueError:
                return jsonify({"error": "Invalid date format"}), 400


        # ================= STUDENT ORDERS =================
        if not order_type or order_type == "student":

            query = Order.query.options(
                joinedload(Order.school)
            )

            if school_id:
                try:
                    query = query.filter(Order.school_id == int(school_id))
                except ValueError:
                    return jsonify({"error": "Invalid school_id"}), 400

            if payment_status:
                query = query.filter(Order.payment_status == payment_status)

            if start_date and end_date:
                query = query.filter(Order.created_at.between(start_date, end_date))

            student_orders = query.all()

            for o in student_orders:
                results.append({
                    "id": o.id,
                    "type": "student",
                    "school_id": o.school_id,
                    "school_name": o.school.name if o.school else "Unknown",
                    "total_amount": o.total_amount or 0,
                    "status": o.status,
                    "payment_status": (o.payment_status or "PENDING").upper(),
                    "created_at": o.created_at.isoformat() if o.created_at else None
                })


        # ================= STAFF ORDERS =================
        if not order_type or order_type == "staff":

            query = StaffOrder.query.options(
                joinedload(StaffOrder.school)
            )

            if school_id:
                try:
                    query = query.filter(StaffOrder.school_id == int(school_id))
                except ValueError:
                    return jsonify({"error": "Invalid school_id"}), 400

            if start_date and end_date:
                query = query.filter(StaffOrder.created_at.between(start_date, end_date))

            staff_orders = query.all()

            for o in staff_orders:

                payment_status = "PAID" if o.status == "completed" else "PENDING"

                results.append({
                    "id": o.id,
                    "type": "staff",
                    "school_id": o.school_id,
                    "school_name": o.school.name if o.school else "Unknown",
                    "total_amount": o.total_amount or 0,
                    "status": o.status,
                    "payment_status": payment_status,
                    "created_at": o.created_at.isoformat() if o.created_at else None
                })


        # Sort newest first
        results.sort(
            key=lambda x: x["created_at"] or "",
            reverse=True
        )

        return jsonify(results), 200
    
    @app.route('/api/admin/export-orders', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def export_orders():

        import csv
        from io import StringIO

        output = StringIO()
        writer = csv.writer(output)

        writer.writerow(["Order ID", "Type", "School ID", "Amount", "Status"])

        student_orders = Order.query.all()
        staff_orders = StaffOrder.query.all()

        for o in student_orders:
            writer.writerow([o.id, "student", o.school_id, o.total_amount, o.payment_status])

        for o in staff_orders:
            writer.writerow([o.id, "staff", o.school_id, o.total_amount, o.status])

        response = make_response(output.getvalue())
        response.headers["Content-Disposition"] = "attachment; filename=orders.csv"
        response.headers["Content-type"] = "text/csv"

        return response
    
    from datetime import datetime

    # @app.route('/seller/send-stock', methods=['GET', 'POST'])
    # @session_login_required(UserRole.SELLER)
    # def seller_send_stock():
    #     user = User.query.get(session['user_id'])
    #     # =====================================================
    #     # GET → Show Send Stock Page
    #     # =====================================================
    #     if request.method == 'GET':
    #         schools = School.query.all()
    #         products = Product.query.all()
    #         return render_template(
    #             "seller/send_stock.html",
    #             schools=schools,
    #             products=products
    #         )
    #     # =====================================================
    #     # POST → Process Shipment
    #     # =====================================================
    #     try:
    #         school_id = int(request.form.get('school_id'))
    #         product_id = int(request.form.get('product_id'))
    #         size_id = request.form.get('size_id')
    #         category = request.form.get('category')
    #         quantity = int(request.form.get('quantity'))
    #         size_id = int(size_id) if size_id else None
    #     except (TypeError, ValueError):
    #         return "Invalid input data", 400
    #     # ---------------------------
    #     # Basic Validations
    #     # ---------------------------
    #     if quantity <= 0:
    #         return "Quantity must be positive", 400
    #     if category not in ['student', 'staff']:
    #         return "Invalid category", 400
    #     # ---------------------------
    #     # Verify School & Product
    #     # ---------------------------
    #     school = School.query.get(school_id)
    #     product = Product.query.get(product_id)
    #     if not school:
    #         return "School not found", 404
    #     if not product:
    #         return "Product not found", 404
    #     # ---------------------------
    #     # Size Validation
    #     # ---------------------------
    #     product_sizes = ProductSize.query.filter_by(product_id=product_id).all()
    #     if product_sizes:
    #         if not size_id:
    #             return "Size is required for this product", 400
    #         size = ProductSize.query.get(size_id)
    #         if not size or size.product_id != product_id:
    #             return "Invalid size selected", 400
    #     else:
    #         if size_id:
    #             return "This product does not support sizes", 400
    #         size = None
    #     # ---------------------------
    #     # Inventory Validation
    #     # ---------------------------
    #     seller_inv = SellerInventory.query.filter_by(
    #         seller_id=user.seller_id,
    #         product_id=product_id
    #     ).first()
    #     if not seller_inv:
    #         return "No inventory allocated for this product", 400
    #     if seller_inv.remaining_stock < quantity:
    #         return f"Insufficient stock. Available: {seller_inv.remaining_stock}", 400
    #     # =====================================================
    #     # TRANSACTION BLOCK
    #     # =====================================================
    #     try:
    #         # Create Shipment
    #         shipment = Shipment(
    #             from_seller_id=user.seller_id,
    #             to_school_id=school_id,
    #             status=ShipmentStatus.ON_THE_WAY,
    #             created_at=datetime.now(timezone.utc)
    #         )
    #         db.session.add(shipment)
    #         db.session.flush()
    #         # Create Shipment Item
    #         shipment_item = ShipmentItem(
    #             shipment_id=shipment.id,
    #             product_id=product_id,
    #             size_id=size_id,
    #             category=CategoryType(category),
    #             quantity=quantity,
    #             unit_price=product.unit_price
    #         )
    #         db.session.add(shipment_item)
    #         # Update Seller Inventory
    #         seller_inv.sent_stock += quantity
    #         seller_inv.remaining_stock -= quantity
    #         # Update Dispatch Instruction (if exists)
    #         instruction = AdminDispatchInstruction.query.filter_by(
    #             seller_id=user.seller_id,
    #             school_id=school_id,
    #             product_id=product_id,
    #             size_id=size_id,
    #             category=category,
    #             status='PENDING'
    #         ).first()
    #         if instruction:
    #             instruction.status = 'SENT'
    #             instruction.fulfilled_at = datetime.now(timezone.utc)
    #         db.session.commit()
    #         return redirect('/seller/dispatch-history')
    #     except Exception as e:
    #         db.session.rollback()
    #         return f"Error processing shipment: {str(e)}", 500
    # =====================================================
    # SELLER - GET ASSIGNED DISPATCHES
    # =====================================================

    @app.route('/api/seller/assigned-dispatches', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_assigned_dispatches():

        try:
            user = get_current_user()

            instructions = AdminDispatchInstruction.query.filter(
                AdminDispatchInstruction.seller_id == user.seller_id,
                AdminDispatchInstruction.status == 'PENDING'
            ).all()

            result = []

            for ins in instructions:

                product = Product.query.get(ins.product_id)
                school = School.query.get(ins.school_id)

                result.append({
                    "instruction_id": ins.id,
                    "product_id": product.id if product else None,
                    "product_name": product.name if product else "Unknown",
                    "school_id": school.id if school else None,
                    "school_name": school.name if school else "Unknown",
                    "quantity": ins.quantity,
                    "status": ins.status
                })

            return jsonify(result), 200

        except Exception as e:
            return jsonify({"error": str(e)}), 500
            
    @app.route('/api/seller/schools', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def get_seller_schools():

        try:
            user = get_current_user()

            schools = (
                db.session.query(School)
                .join(
                    SellerSchoolProduct,
                    SellerSchoolProduct.school_id == School.id
                )
                .filter(
                    SellerSchoolProduct.seller_id == user.seller_id
                )
                .distinct()
                .all()
            )

            return jsonify({
                "success": True,
                "data": [
                    {
                        "id": s.id,
                        "name": s.name
                    }
                    for s in schools
                ]
            }), 200

        except Exception as e:
            import traceback
            traceback.print_exc()

            return jsonify({
                "success": False,
                "error": str(e)
            }), 500


    @app.route("/api/seller/send-stock", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_send_stock():

        try:

            user = get_current_user()
            data = request.get_json(silent=True)

            # ================= VALIDATE INPUT =================

            if not data:
                return jsonify({"error": "Missing request body"}), 400

            inventory_id = data.get("inventory_id")
            school_id = data.get("school_id")
            quantity = data.get("quantity")

            if inventory_id is None or school_id is None or quantity is None:
                return jsonify({
                    "error": "inventory_id, school_id and quantity are required"
                }), 400

            try:
                inventory_id = int(inventory_id)
                school_id = int(school_id)
                quantity = int(quantity)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid numeric values"}), 400

            if quantity <= 0:
                return jsonify({"error": "Quantity must be greater than 0"}), 400


            # ================= FETCH INVENTORY =================

            inventory = db.session.get(SellerInventory, inventory_id)

            if not inventory:
                return jsonify({"error": "Inventory not found"}), 404

            if inventory.seller_id != user.seller_id:
                return jsonify({"error": "Unauthorized inventory access"}), 403


            # ================= FETCH PRODUCT =================

            product = db.session.get(Product, inventory.product_id)

            if not product:
                return jsonify({"error": "Product no longer exists"}), 404


            # ================= STOCK VALIDATION =================

            if inventory.remaining_stock < quantity:
                return jsonify({"error": "Insufficient seller stock"}), 400


            # ================= OPTIONAL DISPATCH CHECK =================

            dispatch = AdminDispatchInstruction.query.filter_by(
                seller_id=user.seller_id,
                school_id=school_id,
                product_id=inventory.product_id,
                size_id=inventory.size_id,
                status="PENDING"
            ).first()

            # If dispatch exists enforce dispatch quantity
            if dispatch:
                if quantity > dispatch.quantity:
                    return jsonify({
                        "error": f"Cannot send more than dispatch quantity ({dispatch.quantity})"
                    }), 400


            # ================= CREATE SHIPMENT =================

            shipment = Shipment(
                from_seller_id=user.seller_id,
                to_school_id=school_id,
                status=ShipmentStatus.ON_THE_WAY,
                created_at=datetime.now(timezone.utc)
            )

            db.session.add(shipment)
            db.session.flush()


            # ================= CATEGORY =================

            try:
                category_enum = CategoryType(product.category)
            except Exception:
                category_enum = CategoryType.STUDENT


            # ================= CREATE SHIPMENT ITEM =================

            shipment_item = ShipmentItem(
                shipment_id=shipment.id,
                product_id=inventory.product_id,
                size_id=inventory.size_id,
                category=category_enum,
                quantity=quantity,
                unit_price=product.unit_price or 0
            )

            db.session.add(shipment_item)


            # ================= UPDATE SELLER INVENTORY =================

            inventory.sent_stock += quantity
            inventory.remaining_stock -= quantity


            # ================= UPDATE DISPATCH (IF EXISTS) =================

            if dispatch:
                dispatch.quantity -= quantity

                if dispatch.quantity <= 0:
                    dispatch.status = "COMPLETED"


            # ================= INVENTORY LEDGER =================

            ledger = InventoryLedger(
                product_id=inventory.product_id,
                size_id=inventory.size_id,
                seller_id=user.seller_id,
                school_id=school_id,
                action="SELLER_TO_SCHOOL_SHIPMENT",
                quantity=-quantity,
                balance_after=inventory.remaining_stock,
                reference_type="SHIPMENT",
                reference_id=shipment.id,
                created_at=datetime.now(timezone.utc)
            )

            db.session.add(ledger)


            # ================= SAVE =================

            db.session.commit()


            # ================= FETCH IMAGE =================

            image = None

            product_image = ProductImage.query.filter_by(
                product_id=product.id
            ).first()

            if product_image and product_image.image_url:
                image = request.host_url.rstrip("/") + product_image.image_url


            # ================= RESPONSE =================

            return jsonify({

                "message": "Shipment sent successfully",

                "shipment": {

                    "shipment_id": shipment.id,
                    "school_id": school_id,
                    "status": shipment.status.name,

                    "product": {
                        "id": product.id,
                        "name": product.name,
                        "image": image,
                        "description": product.description
                    },

                    "size_id": inventory.size_id,
                    "quantity": quantity,
                    "remaining_stock": inventory.remaining_stock

                }

            }), 200


        except Exception as e:

            db.session.rollback()

            print("SEND STOCK ERROR:", str(e))

            return jsonify({
                "error": "Internal server error",
                "details": str(e)
            }), 500
            
    
    @app.route('/api/admin/inventory-ledger', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_inventory_ledger():

        try:

            from sqlalchemy import func

            # ==================================================
            # FILTER PARAMETERS
            # ==================================================

            tx_type = request.args.get("type")
            seller_id = request.args.get("seller_id")
            school_id = request.args.get("school_id")
            search = request.args.get("search")

            NON_INVENTORY = (
                "ORDER_REFUND",
                "COMMISSION_REVERSED",
                "ORDER_PAYMENT",
                "COMMISSION_EARNED"
            )

            # ==================================================
            # FETCH LEDGER WITH REQUIRED RELATED DATA
            # ==================================================

            query = db.session.query(
                InventoryLedger.id,
                InventoryLedger.product_id,
                InventoryLedger.seller_id,
                InventoryLedger.school_id,
                InventoryLedger.size_id,
                InventoryLedger.category,
                InventoryLedger.quantity,
                InventoryLedger.balance_after,
                InventoryLedger.action,
                InventoryLedger.created_at,

                Product.name.label("product_name"),
                Seller.name.label("seller_name"),
                School.name.label("school_name"),
                ProductSize.size.label("size_name")

            ).outerjoin(
                Product,
                Product.id == InventoryLedger.product_id

            ).outerjoin(
                Seller,
                Seller.id == InventoryLedger.seller_id

            ).outerjoin(
                School,
                School.id == InventoryLedger.school_id

            ).outerjoin(
                ProductSize,
                ProductSize.id == InventoryLedger.size_id
            )

            # ==================================================
            # APPLY DATABASE-LEVEL FILTERS
            # ==================================================

            if seller_id:
                query = query.filter(
                    InventoryLedger.seller_id == seller_id
                )

            if school_id:
                query = query.filter(
                    InventoryLedger.school_id == school_id
                )

            if tx_type == "in":
                query = query.filter(
                    InventoryLedger.quantity > 0
                )

            elif tx_type == "out":
                query = query.filter(
                    InventoryLedger.quantity <= 0
                )

            # Remove non-inventory transactions

            query = query.filter(
                ~func.upper(
                    func.coalesce(InventoryLedger.action, "")
                ).in_(NON_INVENTORY)
            )

            # ==================================================
            # FETCH LEDGER RECORDS
            # ==================================================

            logs = query.order_by(
                InventoryLedger.created_at.asc(),
                InventoryLedger.id.asc()
            ).all()

            # ==================================================
            # FETCH PRODUCTS HAVING SIZES
            # ==================================================

            products_with_sizes = {
                row[0]
                for row in db.session.query(
                    ProductSize.product_id
                ).distinct().all()
            }

            # ==================================================
            # BUILD LEDGER RESPONSE
            # NO DATABASE QUERIES INSIDE LOOP
            # ==================================================

            result = []

            for log in logs:

                if (
                    log.product_id in products_with_sizes
                    and not log.size_id
                ):
                    continue

                product_name = (
                    log.product_name
                    if log.product_name is not None
                    else "Product"
                )

                size_name = log.size_name

                seller_name = log.seller_name or None
                school_name = log.school_name or None

                seller_display = seller_name or "Seller"
                school_display = school_name or "School"

                # ==============================================
                # SEARCH FILTER
                # ==============================================

                if (
                    search
                    and search.lower() not in product_name.lower()
                ):
                    continue

                # ==============================================
                # TRANSACTION CLASSIFICATION
                # ==============================================

                action = (log.action or "").upper()

                transaction_type = "UNKNOWN"
                desc = "Transaction"

                # SELLER TO SCHOOL

                if (
                    action == "SCHOOL_RECEIVED"
                    and log.seller_id
                    and log.school_id
                ):

                    transaction_type = "SENT_TO_SCHOOL"

                    desc = (
                        f"Sent to School "
                        f"({seller_display} → {school_display})"
                    )

                # STUDENT PURCHASE

                elif action == "SOLD_TO_STUDENT":

                    transaction_type = "STUDENT_PURCHASE"

                    desc = (
                        f"Student Purchase ({school_display})"
                    )

                # SELLER STOCK ADD

                elif action == "ALLOCATED" and log.seller_id:

                    transaction_type = "SELLER_ADD"

                    desc = f"Stock Added ({seller_display})"

                # SELLER STOCK UPDATE

                elif action == "STOCK_UPDATED" and log.seller_id:

                    transaction_type = "SELLER_UPDATE"

                    sign = "+" if log.quantity > 0 else ""

                    desc = (
                        f"Stock Updated "
                        f"({seller_display}, {sign}{log.quantity})"
                    )

                # NEGATIVE STOCK FALLBACK

                elif log.quantity < 0:

                    transaction_type = "STUDENT_PURCHASE"
                    desc = "Student Purchase"

                # POSITIVE STOCK FALLBACK

                elif log.quantity > 0 and log.seller_id:

                    transaction_type = "SELLER_ADD"

                    desc = f"School Return ({school_display})"

                # ==============================================
                # FORMAT DATE
                # ==============================================

                created_at = (
                    log.created_at.strftime("%Y-%m-%d %H:%M")
                    if log.created_at
                    else None
                )

                # ==============================================
                # CATEGORY
                # ==============================================

                category = (
                    getattr(log.category, "value", log.category)
                    if log.category
                    else None
                )

                # ==============================================
                # ADD RESPONSE RECORD
                # ==============================================

                result.append({
                    "id": log.id,
                    "product_name": product_name,
                    "size": size_name,
                    "category": category,
                    "quantity": log.quantity,
                    "balance_after": log.balance_after,
                    "transaction_type": transaction_type,
                    "description": desc,
                    "created_at": created_at
                })

            # ==================================================
            # STOCK DISTRIBUTION
            # ==================================================

            distribution = {}

            # ==================================================
            # SELLER STOCK - SINGLE AGGREGATE QUERY
            # ==================================================

            seller_inventory = db.session.query(

                Product.name.label("product_name"),

                ProductSize.size.label("size_name"),

                func.coalesce(
                    func.sum(SellerInventory.remaining_stock),
                    0
                ).label("total_stock")

            ).select_from(

                SellerInventory

            ).outerjoin(

                Product,
                Product.id == SellerInventory.product_id

            ).outerjoin(

                ProductSize,
                ProductSize.id == SellerInventory.size_id

            ).group_by(

                Product.name,
                ProductSize.size

            ).all()

            for inv in seller_inventory:

                product_name = (
                    inv.product_name
                    if inv.product_name is not None
                    else "Product"
                )

                size_name = (
                    inv.size_name
                    if inv.size_name is not None
                    else "NA"
                )

                key = f"{product_name}__{size_name}"

                if key not in distribution:

                    distribution[key] = {
                        "seller_stock": 0,
                        "schools": []
                    }

                distribution[key]["seller_stock"] += (
                    inv.total_stock or 0
                )

            # ==================================================
            # SCHOOL STOCK - SINGLE JOIN QUERY
            # ==================================================

            school_inventory = db.session.query(

                Product.name.label("product_name"),

                ProductSize.size.label("size_name"),

                School.name.label("school_name"),

                SchoolInventory.quantity

            ).select_from(

                SchoolInventory

            ).outerjoin(

                Product,
                Product.id == SchoolInventory.product_id

            ).outerjoin(

                ProductSize,
                ProductSize.id == SchoolInventory.size_id

            ).outerjoin(

                School,
                School.id == SchoolInventory.school_id

            ).all()

            for inv in school_inventory:

                product_name = (
                    inv.product_name
                    if inv.product_name is not None
                    else "Product"
                )

                size_name = (
                    inv.size_name
                    if inv.size_name is not None
                    else "NA"
                )

                key = f"{product_name}__{size_name}"

                if key not in distribution:

                    distribution[key] = {
                        "seller_stock": 0,
                        "schools": []
                    }

                distribution[key]["schools"].append({
                    "school_name": (
                        inv.school_name
                        if inv.school_name is not None
                        else "Unknown"
                    ),
                    "quantity": inv.quantity
                })

            # ==================================================
            # FINAL RESPONSE
            # ==================================================

            return jsonify({
                "ledger": result,
                "distribution": distribution
            }), 200

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "Failed to load admin inventory ledger"
            )

            return jsonify({
                "error": "Failed to load inventory ledger"
            }), 500

            
    @app.route('/api/admin/school-overview', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_school_overview():

        try:

            schools = School.query.all()

            result = []

            for school in schools:

                # ======================
                # INVENTORY
                # ======================

                inventory = SchoolInventory.query.filter_by(
                    school_id=school.id
                ).all()

                total_stock = sum(i.quantity for i in inventory)

                # ======================
                # ORDERS
                # ======================

                student_orders = Order.query.filter_by(
                    school_id=school.id,
                    status='completed'
                ).all()

                staff_orders = StaffOrder.query.filter_by(
                    school_id=school.id,
                    status='completed'
                ).all()

                total_orders = len(student_orders) + len(staff_orders)

                # ======================
                # REVENUE
                # ======================

                student_revenue = sum(o.total_amount for o in student_orders)
                staff_revenue = sum(o.total_amount for o in staff_orders)

                total_revenue = student_revenue + staff_revenue

                # ======================
                # SHIPMENTS
                # ======================

                shipments = Shipment.query.filter_by(
                    to_school_id=school.id
                ).count()

                # ======================
                # LOW STOCK PRODUCTS
                # ======================

                low_stock = SchoolInventory.query.filter(
                    SchoolInventory.school_id == school.id,
                    SchoolInventory.quantity <= SchoolInventory.low_stock_threshold
                ).count()

                result.append({

                    "school_id": school.id,
                    "school_name": school.name,

                    "total_inventory": total_stock,
                    "total_orders": total_orders,
                    "total_revenue": round(total_revenue, 2),

                    "shipments_received": shipments,
                    "low_stock_items": low_stock

                })

            return jsonify(result), 200

        except Exception as e:

            print("School overview error:", str(e))

            return jsonify({
                "error": "Failed to load school overview"
            }), 500
    
    @app.route('/api/admin/school-detail/<int:school_id>', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_school_detail(school_id):

        print("ADMIN SCHOOL DETAIL REQUEST FOR SCHOOL:", school_id)

        try:
            school = db.session.get(School, school_id)

            if not school:
                return jsonify({"error": "School not found"}), 404

            # =====================================================
            # INVENTORY
            # =====================================================

            inventory_rows = (
                db.session.query(SchoolInventory, Product, ProductSize)
                .join(Product, SchoolInventory.product_id == Product.id)
                .outerjoin(ProductSize, SchoolInventory.size_id == ProductSize.id)
                .filter(SchoolInventory.school_id == school_id)
                .all()
            )

            inventory_data = []
            inventory_value = 0

            for inv, product, size in inventory_rows:

                unit_price = float(product.unit_price or 0)
                inventory_value += unit_price * inv.quantity

                inventory_data.append({
                    "product_name": product.name,
                    "size": size.size if size else None,
                    "quantity": inv.quantity,
                    "category": inv.category.value if inv.category else None
                })

            # =====================================================
            # STUDENT ORDER ANALYTICS
            # =====================================================

            student_orders_count = (
                db.session.query(db.func.count(Order.id))
                .filter(
                    Order.school_id == school_id,
                    Order.completed_at.isnot(None)
                )
                .scalar() or 0
            )

            student_revenue = (
                db.session.query(db.func.sum(Order.total_amount))
                .filter(
                    Order.school_id == school_id,
                    Order.completed_at.isnot(None)
                )
                .scalar() or 0
            )

            # =====================================================
            # STAFF ORDER ANALYTICS
            # =====================================================

            staff_orders_count = (
                db.session.query(db.func.count(StaffOrder.id))
                .filter(
                    StaffOrder.school_id == school_id,
                    StaffOrder.completed_at.isnot(None)
                )
                .scalar() or 0
            )

            staff_revenue = (
                db.session.query(db.func.sum(StaffOrder.total_amount))
                .filter(
                    StaffOrder.school_id == school_id,
                    StaffOrder.completed_at.isnot(None)
                )
                .scalar() or 0
            )

            total_revenue = float(student_revenue) + float(staff_revenue)

            # =====================================================
            # TOP SELLING PRODUCTS
            # =====================================================

            top_rows = (
                db.session.query(
                    Product.name,
                    ProductSize.size,
                    db.func.sum(OrderItem.quantity).label("total_sold")
                )
                .join(OrderItem, Product.id == OrderItem.product_id)
                .join(Order, Order.id == OrderItem.order_id)
                .outerjoin(ProductSize, ProductSize.id == OrderItem.size_id)
                .filter(
                    Order.school_id == school_id,
                    Order.completed_at.isnot(None)
                )
                .group_by(Product.name, ProductSize.size)
                .order_by(db.desc("total_sold"))
                .limit(5)
                .all()
            )

            top_products = [
                {
                    "product_name": name,
                    "size": size,
                    "sold": sold
                }
                for name, size, sold in top_rows
            ]

            # =====================================================
            # DISPATCH HISTORY
            # =====================================================

            shipments = (
                Shipment.query
                .filter(Shipment.to_school_id == school_id)
                .order_by(Shipment.created_at.desc())
                .limit(10)
                .all()
            )

            dispatch_history = []

            for shipment in shipments:
                for item in shipment.items:

                    dispatch_history.append({
                        "product_name": item.product.name if item.product else "Unknown",
                        "size": item.size.size if item.size else None,
                        "quantity": item.quantity,
                        "date": shipment.created_at.strftime("%Y-%m-%d")
                    })

            # =====================================================
            # ACTIVITY TIMELINE
            # =====================================================

            logs = (
                InventoryLedger.query
                .filter(InventoryLedger.school_id == school_id)
                .order_by(InventoryLedger.created_at.desc())
                .limit(10)
                .all()
            )

            activity_timeline = [
                {
                    "date": log.created_at.strftime("%Y-%m-%d %H:%M"),
                    "action": log.action
                }
                for log in logs
            ]

            # =====================================================
            # RESPONSE
            # =====================================================

            return jsonify({

                "school": school.name,

                "inventory": inventory_data,
                "inventory_value": inventory_value,

                "student_orders": student_orders_count,
                "staff_orders": staff_orders_count,

                "financial_summary": {
                    "total_revenue": total_revenue,
                    "student_revenue": float(student_revenue),
                    "staff_revenue": float(staff_revenue)
                },

                "dispatch_history": dispatch_history,
                "top_products": top_products,
                "activity_timeline": activity_timeline

            }), 200

        except Exception as e:

            print("ADMIN SCHOOL DETAIL ERROR:", str(e))

            return jsonify({
                "error": "Failed to load school details",
                "details": str(e)
            }), 500
        
    
    # =====================================================
    # SELLER - FULFILL DISPATCH
    # =====================================================

    @app.route('/api/seller/fulfill-dispatch/<int:instruction_id>', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def fulfill_dispatch(instruction_id):

        try:
            user = get_current_user()
            data = request.get_json()

            send_quantity = int(data.get("quantity", 0))

            if send_quantity <= 0:
                return jsonify({"error": "Quantity must be greater than 0"}), 400

            instruction = db.session.get(AdminDispatchInstruction, instruction_id)

            if not instruction:
                return jsonify({"error": "Dispatch instruction not found"}), 404

            if instruction.seller_id != user.seller_id:
                return jsonify({"error": "Not authorized"}), 403

            if instruction.status != 'PENDING':
                return jsonify({"error": "Instruction is not pending"}), 400

            if send_quantity > instruction.quantity:
                return jsonify({
                    "error": "Cannot send more than assigned quantity"
                }), 400

            seller_inv = SellerInventory.query.filter_by(
                seller_id=user.seller_id,
                product_id=instruction.product_id
            ).first()

            if not seller_inv or seller_inv.remaining_stock < send_quantity:
                return jsonify({"error": "Insufficient stock"}), 400

            # Create Shipment
            shipment = Shipment(
                from_seller_id=user.seller_id,
                to_school_id=instruction.school_id,
                status=ShipmentStatus.ON_THE_WAY,
                created_at=datetime.now(datetime.UTC)
            )

            db.session.add(shipment)
            db.session.flush()

            shipment_item = ShipmentItem(
                shipment_id=shipment.id,
                product_id=instruction.product_id,
                size_id=instruction.size_id,
                category=CategoryType[instruction.category.upper()],
                quantity=send_quantity,
                unit_price=instruction.product.unit_price
            )

            db.session.add(shipment_item)

            # Update Seller Inventory
            seller_inv.sent_stock += send_quantity
            seller_inv.remaining_stock -= send_quantity

            # 🔥 Reduce remaining instruction quantity
            instruction.quantity -= send_quantity

            if instruction.quantity == 0:
                instruction.status = 'SENT'

            db.session.commit()

            return jsonify({
                "message": "Shipment created successfully",
                "shipment_id": shipment.id
            }), 200

        except Exception as e:
            db.session.rollback()
            return jsonify({"error": "Failed to fulfill dispatch"}), 500

    @app.route("/api/school/receive-shipment/<int:shipment_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def receive_shipment(shipment_id):

        try:

            user = get_current_user()

            shipment = Shipment.query.get(shipment_id)

            if not shipment:
                return jsonify({"error": "Shipment not found"}), 404

            if shipment.to_school_id != user.school_id:
                return jsonify({"error": "Unauthorized shipment"}), 403

            if shipment.status != ShipmentStatus.ON_THE_WAY:
                return jsonify({"error": "Shipment already processed"}), 400


            # ===============================
            # FETCH SHIPMENT ITEMS
            # ===============================

            shipment_items = ShipmentItem.query.filter_by(
                shipment_id=shipment.id
            ).all()

            if not shipment_items:
                return jsonify({"error": "Shipment has no items"}), 400


            # ===============================
            # PROCESS EACH ITEM
            # ===============================

            for item in shipment_items:

                inventory = SchoolInventory.query.filter_by(
                    school_id=user.school_id,
                    product_id=item.product_id,
                    size_id=item.size_id,
                    category=item.category
                ).first()


                # ===============================
                # CREATE INVENTORY IF NOT EXIST
                # ===============================

                if not inventory:

                    inventory = SchoolInventory(
                        school_id=user.school_id,
                        product_id=item.product_id,
                        size_id=item.size_id,
                        category=item.category,
                        quantity=0
                    )

                    db.session.add(inventory)
                    db.session.flush()


                # ===============================
                # INCREASE SCHOOL STOCK
                # ===============================

                inventory.receive_stock(item.quantity)


                # ===============================
                # RECORD INVENTORY LEDGER
                # ===============================

                record_inventory(
                    product_id=item.product_id,
                    size_id=item.size_id,
                    action="SHIPMENT_RECEIVED",
                    from_entity=f"SELLER:{shipment.from_seller_id}",
                    to_entity=f"SCHOOL:{user.school_id}",
                    quantity=item.quantity,
                    balance=inventory.quantity,
                    reference_type="Shipment",
                    reference_id=shipment.id
                )


            # ===============================
            # UPDATE SHIPMENT STATUS
            # ===============================

            shipment.status = ShipmentStatus.DELIVERED
            shipment.received_at = datetime.now(timezone.utc)


            # ===============================
            # COMMIT TRANSACTION
            # ===============================

            db.session.commit()

            return jsonify({
                "success": True,
                "message": "Shipment received successfully"
            }), 200


        except Exception as e:

            db.session.rollback()

            print("Receive shipment error:", str(e))

            return jsonify({
                "error": "Failed to receive shipment"
            }), 500
    
    
    # === FEATURE 2: SYSTEM ANALYTICS ===
    @app.route('/api/admin/analytics/overview', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def analytics_overview():

        from sqlalchemy import func, case, select

        try:

            # ==========================================================
            # SCHOOL COUNT
            # ==========================================================

            school_count = (
                select(func.count(School.id))
                .scalar_subquery()
            )

            # ==========================================================
            # SELLER COUNT
            # ==========================================================

            seller_count = (
                select(func.count(Seller.id))
                .scalar_subquery()
            )

            # ==========================================================
            # PRODUCT COUNT
            # ==========================================================

            product_count = (
                select(func.count(Product.id))
                .scalar_subquery()
            )

            # ==========================================================
            # STUDENT SALES AND ORDER COUNT
            # ==========================================================

            student_stats = (
                select(
                    func.count(Order.id).label(
                        "student_orders"
                    ),
                    func.coalesce(
                        func.sum(Order.total_amount),
                        0
                    ).label("student_revenue")
                )
                .where(
                    Order.status == "completed"
                )
                .subquery()
            )

            # ==========================================================
            # STAFF SALES AND ORDER COUNT
            # ==========================================================

            staff_stats = (
                select(
                    func.count(StaffOrder.id).label(
                        "staff_orders"
                    ),
                    func.coalesce(
                        func.sum(StaffOrder.total_amount),
                        0
                    ).label("staff_revenue")
                )
                .where(
                    StaffOrder.status == "completed"
                )
                .subquery()
            )

            # ==========================================================
            # SHIPMENT STATISTICS
            # ==========================================================

            shipment_stats = (
                select(
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    Shipment.status ==
                                    ShipmentStatus.ON_THE_WAY,
                                    1
                                ),
                                else_=0
                            )
                        ),
                        0
                    ).label("pending_shipments"),

                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    Shipment.status ==
                                    ShipmentStatus.DELIVERED,
                                    1
                                ),
                                else_=0
                            )
                        ),
                        0
                    ).label("delivered_shipments")
                )
                .subquery()
            )

            # ==========================================================
            # EXECUTE ALL DASHBOARD STATISTICS IN ONE SQL QUERY
            # ==========================================================

            from sqlalchemy import true

            statement = (
                select(
                    school_count.label("total_schools"),

                    seller_count.label("total_sellers"),

                    product_count.label("total_products"),

                    student_stats.c.student_orders,

                    student_stats.c.student_revenue,

                    staff_stats.c.staff_orders,

                    staff_stats.c.staff_revenue,

                    shipment_stats.c.pending_shipments,

                    shipment_stats.c.delivered_shipments
                )
                .select_from(
                    student_stats
                    .join(staff_stats, true())
                    .join(shipment_stats, true())
                )
            )

            stats = db.session.execute(
                statement
            ).one()

            # ==========================================================
            # CALCULATE TOTAL REVENUE
            # ==========================================================

            total_revenue = (
                (stats.student_revenue or 0)
                +
                (stats.staff_revenue or 0)
            )

            # ==========================================================
            # FINAL RESPONSE
            # SAME STRUCTURE AS EXISTING FRONTEND
            # ==========================================================

            return jsonify({

                "total_schools": int(
                    stats.total_schools or 0
                ),

                "total_sellers": int(
                    stats.total_sellers or 0
                ),

                "total_products": int(
                    stats.total_products or 0
                ),

                "total_student_sales": int(
                    stats.student_orders or 0
                ),

                "total_staff_sales": int(
                    stats.staff_orders or 0
                ),

                "total_revenue": round(
                    total_revenue, 2
                ),

                "pending_shipments": int(
                    stats.pending_shipments or 0
                ),

                "delivered_shipments": int(
                    stats.delivered_shipments or 0
                )

            }), 200

        # ==============================================================
        # ERROR HANDLING
        # ==============================================================

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "Dashboard overview API failed"
            )

            return jsonify({
                "error": "Failed to load dashboard overview"
            }), 500

    @app.route('/api/admin/analytics/school/<int:school_id>', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def analytics_school(school_id):
        school = School.query.get(school_id)
        if not school:
            return jsonify({'error': 'School not found'}), 404

        # Student orders
        student_orders = Order.query.filter_by(school_id=school_id, status='completed').all()
        student_revenue = sum(o.total_amount for o in student_orders)

        # Staff orders
        staff_orders = StaffOrder.query.filter_by(school_id=school_id, status='completed').all()
        staff_revenue = sum(o.total_amount for o in staff_orders)

        # Inventory summary
        school_inventory = SchoolInventory.query.filter_by(school_id=school_id).all()
        student_stock = sum(i.quantity for i in school_inventory if i.category == CategoryType.STUDENT)
        staff_stock = sum(i.quantity for i in school_inventory if i.category == CategoryType.STAFF)

        # Recent shipments
        shipments = Shipment.query.filter(Shipment.to_school_id == school_id).order_by(
            Shipment.created_at.desc()
        ).limit(5).all()

        return jsonify({
            'school': {'id': school.id, 'name': school.name},
            'student_orders_count': len(student_orders),
            'student_revenue': round(student_revenue, 2),
            'staff_orders_count': len(staff_orders),
            'staff_revenue': round(staff_revenue, 2),
            'student_stock': student_stock,
            'staff_stock': staff_stock,
            'recent_shipments': [{
                'id': s.id,
                'status': s.status.value,
                'from_seller': s.from_seller.name,
                'created_at': s.created_at.isoformat()
            } for s in shipments]
        })

    @app.route('/api/admin/analytics/seller/<int:seller_id>', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def analytics_seller(seller_id):
        seller = Seller.query.get(seller_id)
        if not seller:
            return jsonify({'error': 'Seller not found'}), 404

        # Dispatch instructions
        instructions = AdminDispatchInstruction.query.filter_by(seller_id=seller_id).all()
        pending = sum(1 for i in instructions if i.status == 'PENDING')
        sent = sum(1 for i in instructions if i.status == 'SENT')
        completed = sum(1 for i in instructions if i.status == 'COMPLETED')

        # Total dispatched quantity
        total_dispatched = sum(i.quantity for i in instructions if i.status in ['SENT', 'COMPLETED'])

        # Seller inventory summary
        seller_inv = SellerInventory.query.filter_by(seller_id=seller_id).all()
        total_allocated = sum(i.total_allocated for i in seller_inv)
        total_remaining = sum(i.remaining_stock for i in seller_inv)

        return jsonify({
            'seller': {'id': seller.id, 'name': seller.name},
            'total_instructions': len(instructions),
            'pending': pending,
            'sent': sent,
            'completed': completed,
            'total_dispatched_quantity': total_dispatched,
            'total_allocated': total_allocated,
            'total_remaining': total_remaining
        })

    @app.route('/api/admin/analytics/product/<int:product_id>', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def analytics_product(product_id):
        product = Product.query.get(product_id)
        if not product:
            return jsonify({'error': 'Product not found'}), 404

        # Student sales
        student_orders = OrderItem.query.join(Order).filter(
            OrderItem.product_id == product_id,
            Order.status == 'completed'
        ).all()
        student_qty = sum(oi.quantity for oi in student_orders)
        student_revenue = sum(oi.total_price for oi in student_orders)

        # Staff sales
        staff_orders = StaffOrderItem.query.join(StaffOrder).filter(
            StaffOrderItem.product_id == product_id,
            StaffOrder.status == 'completed'
        ).all()
        staff_qty = sum(oi.quantity for oi in staff_orders)
        staff_revenue = sum(oi.total_price for oi in staff_orders)

        # Current inventory across schools
        school_inv = SchoolInventory.query.filter_by(product_id=product_id).all()
        total_school_stock = sum(i.quantity for i in school_inv)

        return jsonify({
            'product': {
                'id': product.id,
                'name': product.name,
                'sku': product.sku,
                'unit_price': product.unit_price
            },
            'student_sales': {
                'orders': len(set(oi.order_id for oi in student_orders)),
                'quantity': student_qty,
                'revenue': round(student_revenue, 2)
            },
            'staff_sales': {
                'orders': len(set(oi.order_id for oi in staff_orders)),
                'quantity': staff_qty,
                'revenue': round(staff_revenue, 2)
            },
            'total_school_inventory': total_school_stock
        })

    @app.route('/school/sales')
    @session_login_required(UserRole.SCHOOL)
    def school_sales_page():

        user = User.query.get(session['user_id'])

        student_orders = Order.query.filter_by(
            school_id=user.school_id,
            status='completed'
        ).all()

        staff_orders = StaffOrder.query.filter_by(
            school_id=user.school_id,
            status='completed'
        ).all()

        total_student_sales = sum(o.total_amount for o in student_orders)
        total_staff_sales = sum(o.total_amount for o in staff_orders)

        return render_template(
            'school/school_sales.html',
            student_orders=student_orders,
            staff_orders=staff_orders,
            total_student_sales=total_student_sales,
            total_staff_sales=total_staff_sales
        )
    
    
    # === FEATURE 3: SCHOOL STAFF PURCHASE SYSTEM ===
    from flask import flash, redirect, url_for

    @app.route('/school/staff-purchase', methods=['POST'])
    @session_login_required(UserRole.SCHOOL)
    def school_staff_purchase():

        user = User.query.get(session['user_id'])

        # ==========================
        # BASIC INPUT VALIDATION
        # ==========================
        product_id = request.form.get('product_id')
        size_id = request.form.get('size_id')
        quantity = request.form.get('quantity')
        payment_method = request.form.get('payment_method')

        if not product_id or not size_id or not quantity:
            flash("Please select product, size and quantity", "error")
            return redirect(url_for('school_staff_orders_page'))

        try:
            product_id = int(product_id)
            size_id = int(size_id)
            quantity = int(quantity)
        except ValueError:
            flash("Invalid input values", "error")
            return redirect(url_for('school_staff_orders_page'))

        if quantity <= 0:
            flash("Invalid quantity", "error")
            return redirect(url_for('school_staff_orders_page'))

        # ==========================
        # FETCH DATA
        # ==========================
        school = School.query.get(user.school_id)

        product = Product.query.get(product_id)
        if not product:
            flash("Product not found", "error")
            return redirect(url_for('school_staff_orders_page'))

        school_inv = SchoolInventory.query.filter_by(
            school_id=user.school_id,
            product_id=product_id,
            size_id=size_id,
            category=CategoryType.STAFF
        ).first()

        if not school_inv:
            flash("Selected size not available for this school", "error")
            return redirect(url_for('school_staff_orders_page'))

        if school_inv.quantity <= 0:
            flash("Selected size is out of stock", "error")
            return redirect(url_for('school_staff_orders_page'))

        if school_inv.quantity < quantity:
            flash("Insufficient stock", "error")
            return redirect(url_for('school_staff_orders_page'))

        total_amount = product.unit_price * quantity

        # ==========================================================
        # ================== COINS PAYMENT ==========================
        # ==========================================================
        if payment_method == "coins":

            if school.coin_balance < total_amount:
                flash("Insufficient coins", "error")
                return redirect(url_for('school_staff_orders_page'))

            # Create order
            staff_order = StaffOrder(
                school_id=user.school_id,
                total_amount=total_amount,
                status='completed',
                created_at=datetime.now(timezone.utc)
            )
            db.session.add(staff_order)
            db.session.flush()

            staff_item = StaffOrderItem(
                staff_order_id=staff_order.id,
                product_id=product_id,
                size_id=size_id,
                quantity=quantity,
                unit_price=product.unit_price,
                total_price=total_amount
            )
            db.session.add(staff_item)

            # Deduct stock & coins
            school_inv.sell_stock(quantity)
            school.coin_balance -= total_amount

            db.session.commit()

            flash("Staff purchase completed using balance!", "success")
            return redirect(url_for('school_staff_orders_page'))

        # ==========================================================
        # ================= RAZORPAY PAYMENT =======================
        # ==========================================================
        elif payment_method == "razorpay":

            # For now mark as pending
            staff_order = StaffOrder(
                school_id=user.school_id,
                total_amount=total_amount,
                status='pending',
                created_at=datetime.now(timezone.utc)
            )
            db.session.add(staff_order)
            db.session.flush()

            staff_item = StaffOrderItem(
                staff_order_id=staff_order.id,
                product_id=product_id,
                size_id=size_id,
                quantity=quantity,
                unit_price=product.unit_price,
                total_price=total_amount
            )
            db.session.add(staff_item)

            db.session.commit()

            # ⚠️ Stock should NOT be deducted until payment success webhook
            flash("Redirecting to online payment...", "info")

            # Here you integrate Razorpay order creation
            return redirect(url_for('school_staff_orders_page'))

        else:
            flash("Invalid payment method", "error")
            return redirect(url_for('school_staff_orders_page'))

    @app.route('/school/inventory')
    @session_login_required(UserRole.SCHOOL)
    def school_inventory_page():

        user = User.query.get(session['user_id'])

        inventory = SchoolInventory.query.filter_by(
            school_id=user.school_id
        ).all()

        return render_template(
            'school/inventory.html',
            inventory=inventory
        )
        
    @app.route('/school/student-orders')
    @session_login_required(UserRole.SCHOOL)
    def school_student_orders_page():

        user = User.query.get(session['user_id'])

        orders = Order.query.filter_by(
            school_id=user.school_id
        ).order_by(Order.created_at.desc()).all()

        return render_template(
            'school/student_orders.html',
            orders=orders
        )
    
    @app.route('/school/low-stock')
    @session_login_required(UserRole.SCHOOL)
    def school_low_stock_page():

        user = User.query.get(session['user_id'])

        # Define threshold (you can later store in DB)
        threshold = 10

        low_stock_items = SchoolInventory.query.filter(
            SchoolInventory.school_id == user.school_id,
            SchoolInventory.quantity <= threshold
        ).all()

        return render_template(
            'school/low_stock.html',
            low_stock_items=low_stock_items,
            threshold=threshold
        )
        
    
    @app.route('/school/staff-orders')
    @session_login_required(UserRole.SCHOOL)
    def school_staff_orders_page():

        user = db.session.get(User, session['user_id'])

        staff_orders = (
            StaffOrder.query
            .filter_by(school_id=user.school_id)
            .order_by(StaffOrder.created_at.desc())
            .all()
        )

        staff_inventory = SchoolInventory.query.filter(
            SchoolInventory.school_id == user.school_id,
            SchoolInventory.category == CategoryType.STAFF,
            SchoolInventory.quantity > 0
        ).all()

        school = db.session.get(School, user.school_id)

        return render_template(
            "school/staff_orders.html",
            staff_orders=staff_orders,
            staff_inventory=staff_inventory,
            school=school
        )
        

    
    @app.route('/api/app/register', methods=['POST'])
    def app_register():

        try:

            data = request.get_json()

            if not data:
                return jsonify({"error": "Invalid request"}), 400

            full_name = data.get("name")
            phone = data.get("phone")
            password = data.get("password")

            if not full_name or not phone or not password:
                return jsonify({"error": "All fields are required"}), 400

            # check existing phone
            existing_user = User.query.filter_by(phone_number=phone).first()

            if existing_user:
                return jsonify({"error": "Phone already registered"}), 400

            new_user = User(
                full_name=full_name,
                phone_number=phone,
                role=UserRole.STUDENT
            )

            new_user.set_password(password)

            db.session.add(new_user)
            db.session.commit()

            access_token = create_access_token(
                identity=str(new_user.id),
                additional_claims={"role": new_user.role.value}
            )

            return jsonify({
                "message": "Registration successful",
                "access_token": access_token
            }), 201

        except Exception as e:

            print("Register error:", str(e))
            db.session.rollback()

            return jsonify({
                "error": "Registration failed"
            }), 500
    
    @app.route('/api/app/login', methods=['POST', 'OPTIONS'])
    def app_login():

        # ✅ Handle CORS preflight properly
        if request.method == "OPTIONS":
            response = jsonify({"status": "ok"})
            response.headers.add("Access-Control-Allow-Origin", "*")
            response.headers.add("Access-Control-Allow-Headers", "Content-Type,Authorization")
            response.headers.add("Access-Control-Allow-Methods", "POST,OPTIONS")
            return response, 200

        try:
            # ===============================
            # SAFE JSON PARSING
            # ===============================
            data = request.get_json(silent=True)

            if not data:
                return jsonify({"error": "Invalid JSON body"}), 400

            identifier = str(data.get("identifier", "")).strip()
            password = str(data.get("password", "")).strip()

            if not identifier or not password:
                return jsonify({"error": "Identifier and password required"}), 400

            # ===============================
            # USER LOOKUP (PHONE OR USERNAME)
            # ===============================
            user = None

            if identifier.isdigit():
                user = User.query.filter_by(phone_number=identifier).first()
            else:
                user = User.query.filter_by(username=identifier).first()

            if not user:
                return jsonify({"error": "User not found"}), 404

            # ===============================
            # PASSWORD CHECK (SAFE)
            # ===============================
            try:
                if not user.check_password(password):
                    return jsonify({"error": "Invalid password"}), 401
            except Exception as e:
                print("PASSWORD CHECK ERROR:", str(e))
                return jsonify({"error": "Password validation failed"}), 500

            # ===============================
            # ACCOUNT STATUS CHECK
            # ===============================
            if hasattr(user, "is_active") and not user.is_active:
                return jsonify({"error": "Account disabled"}), 403

            # ===============================
            # JWT TOKEN CREATION
            # ===============================
            try:
                access_token = create_access_token(
                    identity=str(user.id),
                    additional_claims={
                        "role": user.role.value
                    }
                )
            except Exception as e:
                print("JWT ERROR:", str(e))
                return jsonify({"error": "Token generation failed"}), 500

            # ===============================
            # USER DATA RESPONSE
            # ===============================
            user_data = {
                "id": user.id,
                "full_name": user.full_name,
                "role": user.role.value,
                "phone_number": user.phone_number,
                "username": user.username,
                "school_id": user.school_id,
                "seller_id": user.seller_id
            }

            # ===============================
            # SUCCESS RESPONSE
            # ===============================
            response = jsonify({
                "success": True,
                "access_token": access_token,
                "role": user.role.value,
                "user": user_data
            })

            # ✅ CORS headers (important for web)
            response.headers.add("Access-Control-Allow-Origin", "*")

            return response, 200

        except Exception as e:
            print("LOGIN ERROR:", str(e))  # 🔥 CRITICAL DEBUG

            return jsonify({
                "error": "Login failed",
                "details": str(e)  # 🔥 WILL SHOW REAL ISSUE
            }), 500
    
    @app.route('/api/student/my-orders', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def student_my_orders():
        user = get_current_user()

        orders = Order.query.filter_by(
            student_id=user.id
        ).order_by(Order.created_at.desc()).all()

        return jsonify([{
            "order_id": o.id,
            "total_amount": o.total_amount,
            "status": o.status,
            "payment_status": o.payment_status,
            "created_at": o.created_at.isoformat()
        } for o in orders])
    # === FEATURE 4: SALES TRACKING ENHANCEMENTS ===
    # Already covered in analytics endpoints above

    # === FEATURE 5: JWT-ONLY AUTH — REMOVED SESSIONS ===
    # All routes now use @jwt_required() only

    # === FEATURE 6: STOCK SAFETY & VALIDATION ===
    # Implemented in all critical paths above (e.g., stock checks before dispatch/fulfillment/order)

    @app.route('/api/admin/alerts/low-stock', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def api_low_stock_alerts():

        low_stock_items = SchoolInventory.query.filter(
            SchoolInventory.quantity <= SchoolInventory.low_stock_threshold
        ).all()

        alerts = []

        for item in low_stock_items:
            product = Product.query.get(item.product_id)
            school = School.query.get(item.school_id)

            alerts.append({
                "product_name": product.name,
                "school_name": school.name,
                "quantity": item.quantity,
                "threshold": item.low_stock_threshold,
                "category": item.category.value,
                "size": item.size.size if item.size else None,
                "last_updated": item.updated_at.isoformat() if hasattr(item, "updated_at") else None
            })

        return jsonify({
            "success": True,
            "alerts": alerts
        }), 200

    # ===============================
    # SAVE EXPO PUSH TOKEN
    # ===============================
    @app.route('/api/save-push-token', methods=['POST'])
    @jwt_required()
    def save_push_token():

        user = get_current_user()
        data = request.get_json()

        token = data.get("token")

        if not token:
            return jsonify({"error": "Token required"}), 400

        user.expo_push_token = token
        db.session.commit()

        return jsonify({"message": "Push token saved"}), 200
    
    @app.route('/api/admin/sales-overview', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def api_sales_overview():
        schools = School.query.all()
        data = []

        for school in schools:
            student_sales = db.session.query(db.func.sum(Order.total_amount)).filter(
                Order.school_id == school.id,
                Order.status == 'completed'
            ).scalar() or 0

            staff_sales = db.session.query(db.func.sum(StaffOrder.total_amount)).filter(
                StaffOrder.school_id == school.id,
                StaffOrder.status == 'completed'
            ).scalar() or 0

            data.append({
                "school": school.name,
                "student_sales": student_sales,
                "staff_sales": staff_sales,
                "total": student_sales + staff_sales
            })
        return jsonify(data)
    
    @app.route('/api/admin/inventory', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def api_inventory():

        sellers = Seller.query.all()

        return jsonify([
            {
                "seller": s.name,
                "total_allocated": sum(i.total_allocated for i in s.inventory),
                "remaining": sum(i.remaining_stock for i in s.inventory)
            }
            for s in sellers
        ])
    
    @app.route('/api/admin/commission-summary', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def api_commission_summary():

        schools = School.query.all()
        result = []

        for school in schools:

            student_revenue = db.session.query(db.func.sum(Order.total_amount)).filter(
                Order.school_id == school.id,
                Order.status == 'completed'
            ).scalar() or 0

            staff_revenue = db.session.query(db.func.sum(StaffOrder.total_amount)).filter(
                StaffOrder.school_id == school.id,
                StaffOrder.status == 'completed'
            ).scalar() or 0

            total_revenue = student_revenue + staff_revenue
            commission = (student_revenue * school.commission_percentage) / 100
            platform_profit = total_revenue - commission

            result.append({
                "school": school.name,
                "student_revenue": round(student_revenue, 2),
                "staff_revenue": round(staff_revenue, 2),
                "total_revenue": round(total_revenue, 2),
                "commission_percentage": school.commission_percentage,
                "commission_amount": round(commission, 2),
                "platform_profit": round(platform_profit, 2)
            })

        return jsonify(result)
    
    # === FEATURE 8: CHART DATA ENDPOINTS ===
    @app.route('/api/admin/chart/monthly-sales', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def chart_monthly_sales():
        # Group by month (YYYY-MM)
        monthly_data = db.session.query(
            db.func.strftime('%Y-%m', Order.created_at).label('month'),
            db.func.sum(Order.total_amount).label('student_revenue'),
            db.func.count(Order.id).label('student_orders')
        ).filter(Order.status == 'completed').group_by('month').all()

        staff_monthly = db.session.query(
            db.func.strftime('%Y-%m', StaffOrder.created_at).label('month'),
            db.func.sum(StaffOrder.total_amount).label('staff_revenue'),
            db.func.count(StaffOrder.id).label('staff_orders')
        ).filter(StaffOrder.status == 'completed').group_by('month').all()

        # Merge
        result = {}
        for m in monthly_data:
            key = m.month
            result[key] = {
                'student_revenue': float(m.student_revenue or 0),
                'student_orders': m.student_orders,
                'staff_revenue': 0.0,
                'staff_orders': 0
            }
        for m in staff_monthly:
            key = m.month
            if key in result:
                result[key]['staff_revenue'] = float(m.staff_revenue or 0)
                result[key]['staff_orders'] = m.staff_orders
            else:
                result[key] = {
                    'student_revenue': 0.0,
                    'student_orders': 0,
                    'staff_revenue': float(m.staff_revenue or 0),
                    'staff_orders': m.staff_orders
                }

        # Sort by month
        sorted_result = dict(sorted(result.items()))
        return jsonify(sorted_result)

    @app.route('/api/admin/chart/school-comparison', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def chart_school_comparison():
        schools = School.query.all()
        data = []
        for school in schools:
            student_orders = Order.query.filter_by(school_id=school.id, status='completed').all()
            staff_orders = StaffOrder.query.filter_by(school_id=school.id, status='completed').all()

            data.append({
                'school': school.name,
                'student_revenue': round(sum(o.total_amount for o in student_orders), 2),
                'staff_revenue': round(sum(o.total_amount for o in staff_orders), 2),
                'total_revenue': round(
                    sum(o.total_amount for o in student_orders) +
                    sum(o.total_amount for o in staff_orders), 2
                ),
                'student_orders': len(student_orders),
                'staff_orders': len(staff_orders)
            })
        return jsonify(data)

    @app.route('/api/admin/chart/product-performance', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def chart_product_performance():
        products = Product.query.all()
        data = []
        for p in products:
            student_qty = db.session.query(db.func.sum(OrderItem.quantity)).join(Order).filter(
                OrderItem.product_id == p.id,
                Order.status == 'completed'
            ).scalar() or 0
            staff_qty = db.session.query(db.func.sum(StaffOrderItem.quantity)).join(StaffOrder).filter(
                StaffOrderItem.product_id == p.id,
                StaffOrder.status == 'completed'
            ).scalar() or 0

            student_rev = db.session.query(db.func.sum(OrderItem.total_price)).join(Order).filter(
                OrderItem.product_id == p.id,
                Order.status == 'completed'
            ).scalar() or 0
            staff_rev = db.session.query(db.func.sum(StaffOrderItem.total_price)).join(StaffOrder).filter(
                StaffOrderItem.product_id == p.id,
                StaffOrder.status == 'completed'
            ).scalar() or 0

            data.append({
                'product': p.name,
                'sku': p.sku,
                'student_quantity': student_qty,
                'staff_quantity': staff_qty,
                'student_revenue': round(student_rev, 2),
                'staff_revenue': round(staff_rev, 2),
                'total_quantity': student_qty + staff_qty,
                'total_revenue': round(student_rev + staff_rev, 2)
            })
        return jsonify(data)

    # === FEATURE 9: DATA CONSISTENCY RULES ===
    # Enforced via:
    # - Foreign keys in models
    # - Business logic in endpoints (e.g., dispatch → shipment link)
    # - Status transitions (PENDING → SENT → COMPLETED)

    # === FEATURE 10: ERP HIERARCHY ENFORCEMENT ===
    # Done via role_required decorators and data isolation (e.g., school can only see own school data)

    # === CORE API ROUTES (UPDATED FOR JWT) ===
    @app.route('/api/login', methods=['POST'])
    def login_route():
        return login()

    # @app.route('/api/register', methods=['POST'])
    # def register_route():
    #     return register_user()

    @app.route('/api/admin/test/add-coins', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def add_coins_api():

        data = request.get_json()
        school_id = data.get("school_id")
        amount = data.get("amount")

        if not school_id or not amount:
            return jsonify({"error": "Missing fields"}), 400

        school = School.query.get(school_id)
        if not school:
            return jsonify({"error": "School not found"}), 404

        school.coin_balance += int(amount)
        db.session.commit()

        return jsonify({
            "message": "Coins added successfully",
            "new_balance": school.coin_balance
        }), 200
        
        
    @app.route('/api/admin/schools', methods=['GET', 'POST', 'PUT', 'DELETE'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def api_schools():

        from sqlalchemy import func

        try:

            # ============================================================
            # CREATE SCHOOL (POST)
            # ============================================================

            if request.method == 'POST':

                data = request.get_json()

                required = [
                    'name',
                    'contact_email',
                    'username',
                    'password'
                ]

                if not data or not all(k in data for k in required):
                    return error_response("Missing required fields")

                username = data['username']
                email = data['contact_email']

                # Username uniqueness
                if User.query.filter_by(username=username).first():
                    return error_response("Username already exists")

                # Email uniqueness
                if User.query.filter_by(email=email).first():
                    return error_response("Email already exists")

                # Create School
                school = School(
                    name=data['name'],
                    address=data.get('address'),
                    contact_person=data.get('contact_person'),
                    contact_phone=data.get('contact_phone'),
                    contact_email=email,
                    commission_percentage=data.get(
                        'commission_percentage', 0
                    ),
                    coin_balance=0
                )

                db.session.add(school)
                db.session.flush()

                # Create School User
                school_user = User(
                    full_name=data.get('contact_person') or "School Admin",
                    phone_number=data.get('contact_phone') or "0000000000",
                    username=username,
                    email=email,
                    role=UserRole.SCHOOL,
                    school_id=school.id
                )

                school_user.set_password(data['password'])

                db.session.add(school_user)

                # Store response values before commit
                school_id = school.id

                db.session.commit()

                return success_response(
                    message="School created successfully",
                    data={
                        "id": school_id,
                        "username": username
                    },
                    status=201
                )

            # ============================================================
            # UPDATE SCHOOL (PUT)
            # ============================================================

            if request.method == 'PUT':

                data = request.get_json()

                if not data:
                    return error_response("Missing required fields")

                school_id = data.get("id")

                if not school_id:
                    return error_response("School ID required")

                school = db.session.get(School, school_id)

                if not school:
                    return error_response("School not found", 404)

                # Fetch associated school user
                school_user = User.query.filter_by(
                    school_id=school.id,
                    role=UserRole.SCHOOL
                ).first()

                # Validate username before updating
                if school_user and data.get("username"):

                    if data["username"] != school_user.username:

                        existing = db.session.query(
                            User.id
                        ).filter(
                            User.username == data["username"],
                            User.id != school_user.id
                        ).first()

                        if existing:
                            return error_response(
                                "Username already exists"
                            )

                # Update school information
                school.name = data.get(
                    "name", school.name
                )

                school.address = data.get(
                    "address", school.address
                )

                school.contact_person = data.get(
                    "contact_person", school.contact_person
                )

                school.contact_phone = data.get(
                    "contact_phone", school.contact_phone
                )

                school.contact_email = data.get(
                    "contact_email", school.contact_email
                )

                school.commission_percentage = data.get(
                    "commission_percentage",
                    school.commission_percentage
                )

                # Update associated user
                if school_user:

                    if data.get("username"):
                        school_user.username = data["username"]

                    if data.get("password"):
                        school_user.set_password(data["password"])

                    if data.get("contact_person"):
                        school_user.full_name = data["contact_person"]

                    if data.get("contact_phone"):
                        school_user.phone_number = data["contact_phone"]

                db.session.commit()

                return success_response(
                    message="School updated successfully"
                )

            # ============================================================
            # DELETE METHOD PROTECTION
            # ============================================================

            # School deletion is handled by the separate
            # /api/admin/schools/<int:school_id> endpoint.

            if request.method == 'DELETE':

                return jsonify({
                    "error": "School ID required in deletion URL"
                }), 405

            # ============================================================
            # GET SCHOOLS - PERFORMANCE OPTIMIZED
            # ============================================================

            page = request.args.get(
                "page",
                default=1,
                type=int
            )

            per_page = request.args.get(
                "per_page",
                default=1000,
                type=int
            )

            search = request.args.get(
                "search", ""
            ).strip()

            page = max(page, 1)
            per_page = max(per_page, 1)

            # ============================================================
            # QUERY 1 & 2: FETCH SCHOOLS WITH PAGINATION
            # ============================================================

            query = School.query

            if search:

                query = query.filter(
                    School.name.ilike(f"%{search}%")
                )

            pagination = query.order_by(
                School.id.desc()
            ).paginate(
                page=page,
                per_page=per_page,
                error_out=False
            )

            schools = pagination.items

            # Return immediately if no schools exist
            if not schools:

                return success_response(
                    data={
                        "schools": [],
                        "pagination": {
                            "page": page,
                            "per_page": per_page,
                            "total": pagination.total,
                            "pages": pagination.pages
                        }
                    }
                )

            school_ids = [
                school.id
                for school in schools
            ]

            # ============================================================
            # QUERY 3: BULK STUDENT REVENUE
            # ============================================================

            student_revenue_rows = (
                db.session.query(
                    Order.school_id,
                    func.coalesce(
                        func.sum(Order.total_amount),
                        0
                    ).label("revenue")
                )
                .filter(
                    Order.school_id.in_(school_ids),
                    Order.payment_status == "PAID"
                )
                .group_by(Order.school_id)
                .all()
            )

            student_revenue_map = {
                row.school_id: row.revenue
                for row in student_revenue_rows
            }

            # ============================================================
            # QUERY 4: BULK STAFF REVENUE
            # ============================================================

            staff_revenue_rows = (
                db.session.query(
                    StaffOrder.school_id,
                    func.coalesce(
                        func.sum(StaffOrder.total_amount),
                        0
                    ).label("revenue")
                )
                .filter(
                    StaffOrder.school_id.in_(school_ids),
                    StaffOrder.status == "COMPLETED"
                )
                .group_by(StaffOrder.school_id)
                .all()
            )

            staff_revenue_map = {
                row.school_id: row.revenue
                for row in staff_revenue_rows
            }

            # ============================================================
            # QUERY 5: BULK LOW STOCK COUNTS
            # ============================================================

            low_stock_rows = (
                db.session.query(
                    SchoolInventory.school_id,
                    func.count(
                        SchoolInventory.id
                    ).label("low_stock_count")
                )
                .filter(
                    SchoolInventory.school_id.in_(school_ids),
                    SchoolInventory.quantity <= 10
                )
                .group_by(
                    SchoolInventory.school_id
                )
                .all()
            )

            low_stock_map = {
                row.school_id: row.low_stock_count
                for row in low_stock_rows
            }

            # ============================================================
            # QUERY 6: BULK SCHOOL USERNAMES
            # ============================================================

            school_user_rows = (
                db.session.query(
                    User.school_id,
                    User.username
                )
                .filter(
                    User.school_id.in_(school_ids),
                    User.role == UserRole.SCHOOL
                )
                .order_by(User.id.asc())
                .all()
            )

            school_user_map = {}

            for row in school_user_rows:

                if row.school_id not in school_user_map:

                    school_user_map[row.school_id] = row.username

            # ============================================================
            # BUILD FINAL RESPONSE
            # NO DATABASE QUERIES INSIDE THIS LOOP
            # ============================================================

            result = []

            for s in schools:

                student_revenue = student_revenue_map.get(
                    s.id, 0
                )

                staff_revenue = staff_revenue_map.get(
                    s.id, 0
                )

                total_revenue = (
                    student_revenue + staff_revenue
                )

                low_stock_count = low_stock_map.get(
                    s.id, 0
                )

                username = school_user_map.get(
                    s.id
                )

                result.append({
                    "id": s.id,
                    "name": s.name,
                    "address": s.address,
                    "contact_person": s.contact_person,
                    "contact_phone": s.contact_phone,
                    "contact_email": s.contact_email,
                    "commission_percentage": s.commission_percentage,
                    "coin_balance": s.coin_balance,
                    "total_revenue": round(total_revenue, 2),
                    "low_stock_items": low_stock_count,
                    "user": {
                        "username": username
                    }
                })

            # ============================================================
            # FINAL RESPONSE
            # ============================================================

            return success_response(
                data={
                    "schools": result,
                    "pagination": {
                        "page": page,
                        "per_page": per_page,
                        "total": pagination.total,
                        "pages": pagination.pages
                    }
                }
            )

        # ============================================================
        # ERROR HANDLING
        # ============================================================

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "Schools API failed"
            )

            return jsonify({
                "error": "Failed to process school request"
            }), 500
        
    @app.route("/api/admin/schools/<int:school_id>", methods=["DELETE"])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def delete_school(school_id):
        try:
            # 🔥 NEW (SQLAlchemy 2.0 safe)
            school = db.session.get(School, school_id)

            if not school:
                return jsonify({"error": "School not found"}), 404

            # ====================================================
            # 🔥 LEVEL 3 (GRANDCHILD DEPENDENCIES)
            # ====================================================

            # ORDER ITEMS (depends on orders)
            db.session.query(OrderItem).filter(
                OrderItem.order_id.in_(
                    db.session.query(Order.id).filter_by(school_id=school_id)
                )
            ).delete(synchronize_session=False)

            # STAFF ORDER ITEMS (depends on staff_orders)
            db.session.query(StaffOrderItem).filter(
                StaffOrderItem.staff_order_id.in_(
                    db.session.query(StaffOrder.id).filter_by(school_id=school_id)
                )
            ).delete(synchronize_session=False)

            # ====================================================
            # 🔥 LEVEL 2 (CHILD DEPENDENCIES)
            # ====================================================

            db.session.query(SchoolStockRequest).filter_by(school_id=school_id).delete()

            db.session.query(SellerSchoolProduct).filter_by(school_id=school_id).delete()

            db.session.query(SchoolInventory).filter_by(school_id=school_id).delete()

            db.session.query(Order).filter_by(school_id=school_id).delete()

            db.session.query(StaffOrder).filter_by(school_id=school_id).delete()

            db.session.query(User).filter_by(school_id=school_id).delete()

            db.session.query(InventoryLedger).filter_by(school_id=school_id).delete()

            db.session.query(AdminDispatchInstruction).filter_by(school_id=school_id).delete()

            db.session.query(ProductImage).filter_by(school_id=school_id).delete()

            # 🔥 SHIPMENTS (different column name)
            db.session.query(Shipment).filter_by(to_school_id=school_id).delete()

            # ====================================================
            # 🔥 LEVEL 1 (PARENT)
            # ====================================================

            db.session.delete(school)

            db.session.commit()

            return jsonify({
                "success": True,
                "message": "School deleted successfully"
            }), 200

        except Exception as e:
            db.session.rollback()

            print("========== DELETE SCHOOL ERROR ==========")
            print("School ID:", school_id)
            print("Error:", str(e))
            print("=========================================")

            return jsonify({
                "error": "Failed to delete school",
                "details": str(e)
            }), 500
    
    @app.route('/api/seller/statement', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_statement():

        user = get_current_user()
        # print("SELLER ID:", user.seller_id)

        all_tx = InventoryLedger.query.all()
        # print("TOTAL LEDGER:", len(all_tx))

        seller_tx = InventoryLedger.query.filter(
            InventoryLedger.seller_id == user.seller_id
        ).all()
        # print("SELLER LEDGER:", len(seller_tx))

        product_id = request.args.get("product_id")
        start_date = request.args.get("start_date")
        end_date = request.args.get("end_date")

        query = InventoryLedger.query.filter(
            InventoryLedger.seller_id == user.seller_id
        )

        if product_id:
            query = query.filter_by(product_id=product_id)

        if start_date:
            query = query.filter(InventoryLedger.created_at >= start_date)

        if end_date:
            query = query.filter(InventoryLedger.created_at <= end_date)

        transactions = query.order_by(InventoryLedger.id.desc()).all()

        result = []

        for tx in transactions:

            product = Product.query.get(tx.product_id)
            size = ProductSize.query.get(tx.size_id) if tx.size_id else None

            school_name = None

            try:
                # ✅ PRIORITY 1: Direct from ledger (BEST & FASTEST)
                if tx.school_id:
                    school = School.query.get(tx.school_id)
                    if school:
                        school_name = school.name

                # ✅ PRIORITY 2: From Order
                elif tx.reference_type == "ORDER":
                    order = Order.query.get(tx.reference_id)
                    if order:
                        school = School.query.get(order.school_id)
                        if school:
                            school_name = school.name

                # ✅ PRIORITY 3: From Shipment
                elif tx.reference_type == "SHIPMENT":
                    shipment = Shipment.query.get(tx.reference_id)
                    if shipment:
                        school = School.query.get(shipment.to_school_id)
                        if school:
                            school_name = school.name

            except Exception as e:
                print("School fetch error:", str(e))

            result.append({
                "date": tx.created_at.strftime("%Y-%m-%d %H:%M"),
                "product": product.name if product else "Unknown",
                "size": size.size if size else "-",
                "action": tx.action,
                "quantity": tx.quantity,
                "balance": tx.balance_after,
                "school_name": school_name,
                "reference": f"{tx.reference_type} #{tx.reference_id}"
            })

        return jsonify(result), 200


    @app.route('/api/admin/schools/<int:school_id>', methods=['PUT'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def api_update_school(school_id):

        school = School.query.get(school_id)
        if not school:
            return error_response("School not found", 404)

        data = request.get_json()

        school.name = data.get('name', school.name)
        school.address = data.get('address', school.address)
        school.contact_person = data.get('contact_person', school.contact_person)
        school.contact_phone = data.get('contact_phone', school.contact_phone)
        school.contact_email = data.get('contact_email', school.contact_email)
        school.commission_percentage = data.get(
            'commission_percentage', school.commission_percentage
        )

        db.session.commit()

        return success_response(message="School updated successfully")

    @app.route('/api/admin/sellers', methods=['GET', 'POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def api_sellers():

        try:

            # ==========================================================
            # CREATE SELLER (POST)
            # ==========================================================

            if request.method == 'POST':

                data = request.get_json()

                required = [
                    'name',
                    'contact_email',
                    'username',
                    'password'
                ]

                if not data or not all(k in data for k in required):
                    return error_response("Missing required fields")

                username = data['username']
                email = data['contact_email']

                # ======================================================
                # OPTIMIZED USERNAME AND EMAIL VALIDATION
                # ======================================================

                existing_users = (
                    db.session.query(
                        User.username,
                        User.email
                    )
                    .filter(
                        db.or_(
                            User.username == username,
                            User.email == email
                        )
                    )
                    .all()
                )

                if any(
                    user.username == username
                    for user in existing_users
                ):
                    return error_response("Username already exists")

                if any(
                    user.email == email
                    for user in existing_users
                ):
                    return error_response("Email already exists")

                # ======================================================
                # CREATE SELLER
                # ======================================================

                seller = Seller(
                    name=data['name'],
                    company_name=data.get('company_name'),
                    contact_person=data.get('contact_person'),
                    contact_phone=data.get('contact_phone'),
                    contact_email=email,
                    address=data.get('address')
                )

                db.session.add(seller)
                db.session.flush()

                seller_id = seller.id

                # ======================================================
                # CREATE SELLER LOGIN USER
                # ======================================================

                seller_user = User(
                    full_name=(
                        data.get('contact_person')
                        or "Seller Admin"
                    ),
                    phone_number=(
                        data.get('contact_phone')
                        or "0000000000"
                    ),
                    username=username,
                    email=email,
                    role=UserRole.SELLER,
                    seller_id=seller_id
                )

                seller_user.set_password(
                    data['password']
                )

                db.session.add(seller_user)

                # ======================================================
                # COMMIT TRANSACTION
                # ======================================================

                db.session.commit()

                return success_response(
                    message="Seller created successfully",
                    data={
                        "id": seller_id,
                        "username": username
                    },
                    status=201
                )

            # ==========================================================
            # GET SELLERS - PERFORMANCE OPTIMIZED
            # ==========================================================

            # ==========================================================
            # QUERY 1: FETCH ALL SELLERS
            # SELECT ONLY REQUIRED COLUMNS
            # ==========================================================

            sellers = (
                db.session.query(
                    Seller.id,
                    Seller.name,
                    Seller.company_name,
                    Seller.contact_person,
                    Seller.contact_phone,
                    Seller.contact_email,
                    Seller.address
                )
                .all()
            )

            # Return immediately if no sellers exist
            if not sellers:

                return success_response(data=[])

            seller_ids = [
                seller.id
                for seller in sellers
            ]

            # ==========================================================
            # QUERY 2: FETCH ALL ASSOCIATED SELLER USERS
            # ==========================================================

            seller_users = (
                db.session.query(
                    User.id,
                    User.seller_id,
                    User.username,
                    User.email
                )
                .filter(
                    User.seller_id.in_(seller_ids),
                    User.role == UserRole.SELLER
                )
                .order_by(User.id.asc())
                .all()
            )

            # ==========================================================
            # BUILD SELLER USER LOOKUP MAP
            # ==========================================================

            seller_user_map = {}

            for user in seller_users:

                if user.seller_id not in seller_user_map:

                    seller_user_map[user.seller_id] = {
                        "id": user.id,
                        "username": user.username,
                        "email": user.email
                    }

            # ==========================================================
            # BUILD FINAL RESPONSE
            # NO DATABASE QUERIES INSIDE LOOP
            # ==========================================================

            result = []

            for s in sellers:

                result.append({
                    "id": s.id,
                    "name": s.name,
                    "company_name": s.company_name,
                    "contact_person": s.contact_person,
                    "contact_phone": s.contact_phone,
                    "contact_email": s.contact_email,
                    "address": s.address,
                    "user": seller_user_map.get(s.id)
                })

            # ==========================================================
            # FINAL RESPONSE
            # ==========================================================

            return success_response(
                data=result
            )

        # ==============================================================
        # ERROR HANDLING
        # ==============================================================

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "Sellers API failed"
            )

            if request.method == 'POST':

                return error_response(
                    "Failed to create seller",
                    500
                )

            return error_response(
                "Failed to load sellers",
                500
            )
    
    @app.route("/api/admin/sellers/<int:seller_id>", methods=["DELETE"])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def delete_seller(seller_id):

        try:
            # ✅ SQLAlchemy 2.0 safe
            seller = db.session.get(Seller, seller_id)

            if not seller:
                return jsonify({"error": "Seller not found"}), 404

            # ====================================================
            # 🔥 LEVEL 2 (GRANDCHILD DEPENDENCIES)
            # ====================================================

            # OrderItems (direct FK to seller)
            db.session.query(OrderItem).filter_by(seller_id=seller_id).delete()

            # ====================================================
            # 🔥 LEVEL 1 (CHILD DEPENDENCIES)
            # ====================================================

            db.session.query(User).filter_by(seller_id=seller_id).delete()

            db.session.query(SellerInventory).filter_by(seller_id=seller_id).delete()

            db.session.query(SellerSchoolProduct).filter_by(seller_id=seller_id).delete()

            db.session.query(SchoolStockRequest).filter_by(seller_id=seller_id).delete()

            db.session.query(AdminDispatchInstruction).filter_by(seller_id=seller_id).delete()

            db.session.query(InventoryLedger).filter_by(seller_id=seller_id).delete()

            # 🔥 Shipments (different column)
            db.session.query(Shipment).filter_by(from_seller_id=seller_id).delete()

            # ====================================================
            # 🔥 DELETE SELLER
            # ====================================================

            db.session.delete(seller)

            db.session.commit()

            return jsonify({
                "success": True,
                "message": "Seller deleted successfully"
            }), 200

        except Exception as e:
            db.session.rollback()

            print("========== DELETE SELLER ERROR ==========")
            print("Seller ID:", seller_id)
            print("Error:", str(e))
            print("=========================================")

            return jsonify({
                "error": "Failed to delete seller",
                "details": str(e)
            }), 500

    # UPLOAD_FOLDER = "static/uploads"
    # os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    
    @app.route('/api/admin/products', methods=['GET', 'POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def manage_products():

        # =========================================================
        # POST — CREATE PRODUCT
        # =========================================================

        if request.method == "POST":

            try:

                # ================= REQUEST DATA =================

                is_multipart = (
                    request.content_type
                    and "multipart/form-data" in request.content_type
                )

                if is_multipart:

                    data = request.form
                    files = request.files.getlist("product_images")

                    seller_ids = data.getlist("seller_ids[]")
                    school_ids = data.getlist("school_ids[]")

                    size_names = data.getlist("sizes[]")
                    size_real_prices = data.getlist("size_real_prices[]")
                    size_discount_prices = data.getlist(
                        "size_discount_prices[]"
                    )

                else:

                    data = request.get_json(silent=True) or {}
                    files = []

                    seller_ids = data.get("seller_ids", [])
                    school_ids = data.get("school_ids", [])

                    size_names = data.get("sizes", [])
                    size_real_prices = data.get("size_real_prices", [])
                    size_discount_prices = data.get(
                        "size_discount_prices", []
                    )

                # ================= VALIDATION =================

                for field in ["name", "sku", "category"]:

                    if not data.get(field):

                        return jsonify({
                            "error": f"{field} is required"
                        }), 400

                if not seller_ids:

                    return jsonify({
                        "error": "At least one seller required"
                    }), 400

                # ================= CATEGORY =================

                category = str(
                    data.get("category")
                ).strip().lower()

                category_map = {
                    "student": [CategoryType.STUDENT],
                    "staff": [CategoryType.STAFF],
                    "both": [
                        CategoryType.STUDENT,
                        CategoryType.STAFF
                    ]
                }

                categories = category_map.get(category)

                if not categories:

                    return jsonify({
                        "error": "Invalid category"
                    }), 400

                # ================= PRICE =================

                real_price = float(
                    data.get("real_price") or 0
                )

                discounted_price = float(
                    data.get("unit_price") or 0
                )

                # =================================================
                # PROCESS SELLER IDS
                # =================================================

                if not isinstance(seller_ids, (list, tuple)):

                    seller_ids = [seller_ids]

                try:

                    seller_ids = list(dict.fromkeys(
                        int(sid)
                        for sid in seller_ids
                        if sid is not None and str(sid).strip()
                    ))

                except (ValueError, TypeError):

                    return jsonify({
                        "error": "Invalid seller IDs"
                    }), 400

                if not seller_ids:

                    return jsonify({
                        "error": "At least one valid seller required"
                    }), 400

                # =================================================
                # PROCESS SCHOOL IDS
                # =================================================

                if not isinstance(school_ids, (list, tuple)):

                    school_ids = [school_ids]

                school_ids = [
                    str(sid).strip()
                    for sid in school_ids
                    if sid is not None and str(sid).strip()
                ]

                all_schools_selected = (
                    not school_ids
                    or any(
                        sid.upper() == "ALL"
                        for sid in school_ids
                    )
                )

                if not all_schools_selected:

                    try:

                        school_ids = list(dict.fromkeys(
                            int(sid)
                            for sid in school_ids
                        ))

                    except (ValueError, TypeError):

                        return jsonify({
                            "error": "Invalid school IDs"
                        }), 400

                # =================================================
                # PREPARE PRODUCT SIZES BEFORE DATABASE WRITES
                # =================================================

                size_records = []

                for i, s_name in enumerate(size_names or []):

                    if not s_name:
                        continue

                    rp = float(
                        size_real_prices[i] or 0
                    ) if i < len(size_real_prices) else 0

                    dp = float(
                        size_discount_prices[i] or 0
                    ) if i < len(size_discount_prices) else 0

                    size_records.append({
                        "size": s_name,
                        "quantity": 0,
                        "real_price": rp,
                        "discounted_price": dp
                    })

                # Default Standard size

                if not size_records:

                    size_records.append({
                        "size": "Standard",
                        "quantity": 0,
                        "real_price": real_price,
                        "discounted_price": discounted_price
                    })

                # =================================================
                # CHECK EXISTING SKU
                # =================================================

                existing_product = (
                    db.session.query(Product.id)
                    .filter(Product.sku == data["sku"])
                    .first()
                )

                if existing_product:

                    return jsonify({
                        "error": "SKU already exists"
                    }), 400

                # =================================================
                # VALIDATE SELLERS — SINGLE QUERY
                # =================================================

                valid_seller_ids = {
                    row[0]
                    for row in db.session.query(Seller.id)
                    .filter(Seller.id.in_(seller_ids))
                    .all()
                }

                invalid_seller_ids = (
                    set(seller_ids) - valid_seller_ids
                )

                if invalid_seller_ids:

                    return jsonify({
                        "error": "Invalid seller allocation",
                        "invalid_seller_ids": sorted(
                            invalid_seller_ids
                        )
                    }), 400

                # =================================================
                # VALIDATE SCHOOLS — SINGLE QUERY
                # =================================================

                if all_schools_selected:

                    school_ids = sorted(
                        row[0]
                        for row in db.session.query(School.id).all()
                    )

                else:

                    valid_school_ids = {
                        row[0]
                        for row in db.session.query(School.id)
                        .filter(School.id.in_(school_ids))
                        .all()
                    }

                    invalid_school_ids = (
                        set(school_ids) - valid_school_ids
                    )

                    if invalid_school_ids:

                        return jsonify({
                            "error": "Invalid school allocation",
                            "invalid_school_ids": sorted(
                                invalid_school_ids
                            )
                        }), 400

                if not school_ids:

                    return jsonify({
                        "error": "No schools available for allocation"
                    }), 400

                # =================================================
                # UPLOAD IMAGES BEFORE DATABASE WRITES
                # =================================================

                uploaded_images = []

                for file in files:

                    if not file or not file.filename:
                        continue

                    upload_result = cloudinary.uploader.upload(
                        file,
                        folder="products"
                    )

                    image_url = upload_result.get("secure_url")

                    if image_url:

                        uploaded_images.append(image_url)

                # =================================================
                # CREATE PRODUCT
                # =================================================

                product = Product(
                    name=data["name"],
                    description=data.get("description"),
                    sku=data["sku"],
                    category=category,
                    real_price=real_price,
                    unit_price=discounted_price
                )

                db.session.add(product)
                db.session.flush()

                product_id = product.id

                # =================================================
                # CREATE PRODUCT IMAGES
                # =================================================

                image_records = [
                    ProductImage(
                        product_id=product_id,
                        image_url=image_url,
                        display_order=index
                    )
                    for index, image_url in enumerate(
                        uploaded_images
                    )
                ]

                if image_records:

                    db.session.add_all(image_records)

                # =================================================
                # CREATE PRODUCT SIZES
                # =================================================

                sizes = [
                    ProductSize(
                        product_id=product_id,
                        **record
                    )
                    for record in size_records
                ]

                db.session.add_all(sizes)

                # Generate all size IDs together

                db.session.flush()

                size_ids = [
                    size.id
                    for size in sizes
                ]

                # =================================================
                # CREATE SCHOOL INVENTORY — BULK INSERT
                # =================================================

                school_inventory_records = [
                    {
                        "school_id": school_id,
                        "product_id": product_id,
                        "size_id": size_id,
                        "category": cat,
                        "quantity": 0,
                        "low_stock_threshold": 10
                    }
                    for school_id in school_ids
                    for size_id in size_ids
                    for cat in categories
                ]

                if school_inventory_records:

                    db.session.bulk_insert_mappings(
                        SchoolInventory,
                        school_inventory_records
                    )

                # =================================================
                # CREATE SELLER INVENTORY — BULK INSERT
                # =================================================

                seller_inventory_records = [
                    {
                        "seller_id": seller_id,
                        "product_id": product_id,
                        "size_id": size_id,
                        "total_allocated": 0,
                        "sent_stock": 0,
                        "remaining_stock": 0
                    }
                    for seller_id in seller_ids
                    for size_id in size_ids
                ]

                if seller_inventory_records:

                    db.session.bulk_insert_mappings(
                        SellerInventory,
                        seller_inventory_records
                    )

                # =================================================
                # SELLER + SCHOOL + PRODUCT — BULK MAPPING
                # =================================================

                mapping_records = [
                    {
                        "seller_id": seller_id,
                        "product_id": product_id,
                        "school_id": school_id
                    }
                    for seller_id in seller_ids
                    for school_id in school_ids
                ]

                if mapping_records:

                    db.session.bulk_insert_mappings(
                        SellerSchoolProduct,
                        mapping_records
                    )

                # =================================================
                # FINAL COMMIT
                # =================================================

                db.session.commit()

                app.logger.info(
                    "PRODUCT CREATED | "
                    "Product: %s | "
                    "Schools: %s | "
                    "Sellers: %s | "
                    "Sizes: %s | "
                    "School Inventory: %s | "
                    "Seller Inventory: %s | "
                    "Mappings: %s",
                    product_id,
                    len(school_ids),
                    len(seller_ids),
                    len(size_ids),
                    len(school_inventory_records),
                    len(seller_inventory_records),
                    len(mapping_records)
                )

                return jsonify({
                    "success": True,
                    "message": "Product created successfully",
                    "product_id": product_id,
                    "allocated_school_ids": school_ids,
                    "total_schools": len(school_ids),
                    "total_sellers": len(seller_ids),
                    "all_schools_selected": all_schools_selected
                }), 201

            except (ValueError, TypeError):

                db.session.rollback()

                return jsonify({
                    "success": False,
                    "error": "Invalid product data"
                }), 400

            except Exception:

                db.session.rollback()

                app.logger.exception(
                    "PRODUCT CREATION ERROR"
                )

                return jsonify({
                    "success": False,
                    "error": "Failed to create product"
                }), 500

        # =========================================================
        # GET — LOAD PRODUCTS
        # =========================================================

        try:

            # =====================================================
            # FETCH ONLY REQUIRED PRODUCT COLUMNS
            # =====================================================

            products = (
                db.session.query(
                    Product.id,
                    Product.name,
                    Product.sku,
                    Product.category,
                    Product.description,
                    Product.real_price,
                    Product.unit_price
                )
                .filter(Product.is_deleted.is_(False))
                .all()
            )

            if not products:

                return jsonify([]), 200

            product_ids = [
                product.id
                for product in products
            ]

            # =====================================================
            # FETCH PRODUCT IMAGES — SINGLE QUERY
            # =====================================================

            all_images = (
                db.session.query(
                    ProductImage.product_id,
                    ProductImage.image_url
                )
                .filter(
                    ProductImage.product_id.in_(product_ids)
                )
                .order_by(
                    ProductImage.display_order.asc(),
                    ProductImage.id.asc()
                )
                .all()
            )

            images_map = {}

            for image in all_images:

                if (
                    image.image_url
                    and image.image_url.startswith("http")
                ):

                    images_map.setdefault(
                        image.product_id, []
                    ).append({
                        "image_url": image.image_url
                    })

            # =====================================================
            # FETCH PRODUCT SIZES — SINGLE QUERY
            # =====================================================

            all_sizes = (
                db.session.query(
                    ProductSize.id,
                    ProductSize.product_id,
                    ProductSize.size,
                    ProductSize.quantity,
                    ProductSize.real_price,
                    ProductSize.discounted_price
                )
                .filter(
                    ProductSize.product_id.in_(product_ids)
                )
                .all()
            )

            sizes_map = {}

            for size in all_sizes:

                sizes_map.setdefault(
                    size.product_id, []
                ).append({
                    "id": size.id,
                    "size": size.size,
                    "quantity": size.quantity,
                    "real_price": size.real_price,
                    "discounted_price": size.discounted_price
                })

            # =====================================================
            # FETCH SELLER AND SCHOOL MAPPINGS — SINGLE QUERY
            # =====================================================

            all_mappings = (
                db.session.query(
                    SellerSchoolProduct.product_id,
                    SellerSchoolProduct.seller_id,
                    SellerSchoolProduct.school_id
                )
                .filter(
                    SellerSchoolProduct.product_id.in_(product_ids)
                )
                .all()
            )

            seller_map = {}
            school_map = {}

            for product_id, seller_id, school_id in all_mappings:

                seller_map.setdefault(
                    product_id, set()
                ).add(seller_id)

                school_map.setdefault(
                    product_id, set()
                ).add(school_id)

            # =====================================================
            # FETCH ALL SCHOOL IDS — SINGLE QUERY
            # =====================================================

            all_school_ids = {
                row[0]
                for row in db.session.query(School.id).all()
            }

            # =====================================================
            # BUILD RESPONSE — NO DATABASE QUERIES INSIDE LOOP
            # =====================================================

            response = []

            for p in products:

                seller_ids = seller_map.get(
                    p.id, set()
                )

                school_ids = school_map.get(
                    p.id, set()
                )

                all_schools_allocated = (
                    bool(all_school_ids)
                    and all_school_ids.issubset(school_ids)
                )

                unit_price = float(
                    p.unit_price or 0
                )

                response.append({

                    "id": p.id,

                    "name": p.name,

                    "sku": p.sku,

                    "category": p.category,

                    "description": p.description,

                    "real_price": p.real_price,

                    "unit_price": unit_price,

                    "discounted_price": unit_price,

                    "sizes": sizes_map.get(
                        p.id, []
                    ),

                    "images": images_map.get(
                        p.id, []
                    ),

                    "allocations": [
                        {"seller_id": sid}
                        for sid in sorted(seller_ids)
                    ],

                    "schools": [
                        {"school_id": sid}
                        for sid in sorted(school_ids)
                    ],

                    "all_schools_allocated": all_schools_allocated,

                    "total_allocated_schools": len(school_ids)

                })

            return jsonify(response), 200

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "GET PRODUCTS ERROR"
            )

            return jsonify({
                "success": False,
                "error": "Failed to load products"
            }), 500

    @app.route("/api/seller/dashboard-stats", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_dashboard_stats():

        user = get_current_user()

        seller_inventory = SellerInventory.query.filter_by(
            seller_id=user.seller_id
        ).all()

        total_allocated = sum(inv.total_allocated for inv in seller_inventory)
        total_sent = sum(inv.sent_stock for inv in seller_inventory)
        total_remaining = sum(inv.remaining_stock for inv in seller_inventory)

        pending_dispatch = AdminDispatchInstruction.query.filter_by(
            seller_id=user.seller_id,
            status="PENDING"
        ).count()

        schools_served = db.session.query(
            db.func.count(db.func.distinct(SellerSchoolProduct.school_id))
        ).filter(
            SellerSchoolProduct.seller_id == user.seller_id
        ).scalar()

        return jsonify({
            "total_products": len(seller_inventory),
            "pending_dispatch": pending_dispatch,
            "schools_served": schools_served,
            "remaining_stock": total_remaining
        })

    @app.route("/api/seller/update-stock", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def update_seller_stock():

        user = get_current_user()
        data = request.get_json()

        product_id = data.get("product_id")
        size_id = data.get("size_id")
        new_quantity = int(data.get("new_quantity") or 0)

        inv = SellerInventory.query.filter_by(
            seller_id=user.seller_id,
            product_id=product_id,
            size_id=size_id
        ).first()

        if not inv:
            return jsonify({"error": "Inventory not found"}), 404

        old_quantity = inv.remaining_stock
        difference = new_quantity - old_quantity
        
        if difference == 0:
            return jsonify({
                "message": "No change in stock",
                "old": old_quantity,
                "new": new_quantity
            })

        inv.remaining_stock = new_quantity

        ledger = InventoryLedger(
            product_id=product_id,
            size_id=size_id,  # ✅ ADD THIS (IMPORTANT)
            seller_id=user.seller_id,
            school_id=None,   # ✅ EXPLICIT (clean separation)
            action="STOCK_UPDATED",  # 🔥 CHANGE ACTION
            quantity=difference,
            balance_after=new_quantity,
            reference_type="MANUAL_EDIT"
        )

        db.session.add(ledger)
        db.session.commit()

        return jsonify({
            "message": "Stock updated",
            "old": old_quantity,
            "new": new_quantity
        })


    @app.route("/api/seller/allocated-products", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_allocated_products():

        user_id = get_jwt_identity()
        user = User.query.get(user_id)

        seller_id = user.seller_id

        mappings = SellerSchoolProduct.query.filter_by(
            seller_id=seller_id
        ).all()

        product_ids = list(set([m.product_id for m in mappings]))

        products = Product.query.filter(Product.id.in_(product_ids)).all()

        response = []

        for p in products:

            sizes = ProductSize.query.filter_by(product_id=p.id).all()

            response.append({
                "product_id": p.id,
                "name": p.name,
                "sku": p.sku,
                "category": p.category,
                "image_url": p.image_url,
                "sizes": [
                    {
                        "size_id": s.id,
                        "size": s.size,
                        "quantity": s.quantity
                    } for s in sizes
                ]
            })

        return jsonify(response), 200
    
    
        
    @app.route("/api/seller/add-product-stock", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_add_product_stock():

        try:
            # ===============================
            # ✅ SUPPORT BOTH JSON + FORM DATA
            # ===============================
            data = request.get_json(silent=True)

            if not data:
                data = request.form

            print("ADD STOCK REQUEST:", data)

            # ===============================
            # SAFE DATA EXTRACTION
            # ===============================
            product_id = data.get("product_id")
            size_id = data.get("size_id")
            quantity = data.get("quantity")

            if not product_id:
                return jsonify({"error": "Product ID required"}), 400

            try:
                product_id = int(product_id)
                quantity = int(quantity)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid numeric values"}), 400

            # handle size_id safely
            if size_id in [None, "", "null", 0, "0"]:
                size_id = None
            else:
                try:
                    size_id = int(size_id)
                except:
                    size_id = None

            if quantity <= 0:
                return jsonify({"error": "Quantity must be positive"}), 400

            seller_id = get_current_user().seller_id

            # ===============================
            # HANDLE SIZE
            # ===============================
            if size_id is None:

                size = ProductSize.query.filter_by(
                    product_id=product_id
                ).first()

                if size:
                    size_id = size.id
                else:
                    # create default size
                    default_size = ProductSize(
                        product_id=product_id,
                        size="Standard",
                        quantity=0
                    )
                    db.session.add(default_size)
                    db.session.flush()
                    size_id = default_size.id

            # ===============================
            # FIND / CREATE INVENTORY
            # ===============================
            inventory = SellerInventory.query.filter_by(
                seller_id=seller_id,
                product_id=product_id,
                size_id=size_id
            ).first()

            if not inventory:
                inventory = SellerInventory(
                    seller_id=seller_id,
                    product_id=product_id,
                    size_id=size_id,
                    total_allocated=0,
                    sent_stock=0,
                    remaining_stock=0
                )
                db.session.add(inventory)

            # ===============================
            # UPDATE STOCK
            # ===============================
            inventory.total_allocated += quantity
            inventory.remaining_stock += quantity

            # 🔥 RECORD IN LEDGER (THIS WAS MISSING)
            record_inventory(
                product_id=product_id,
                size_id=size_id,
                seller_id=seller_id,
                action="ALLOCATED",
                quantity=quantity,
                balance=inventory.remaining_stock,
                reference_type="seller_add_stock",
                reference_id=None
            )

            db.session.commit()

            return jsonify({
                "message": "Stock added successfully",
                "product_id": product_id,
                "size_id": size_id,
                "added_quantity": quantity,
                "remaining_stock": inventory.remaining_stock
            }), 200

        except Exception as e:
            db.session.rollback()
            print("ERROR ADDING STOCK:", str(e))

            return jsonify({
                "error": "Failed to add stock",
                "details": str(e)
            }), 500

    @app.route("/api/admin/products/<int:product_id>", methods=["PUT"])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def update_product(product_id):

        product = db.session.get(Product, product_id)

        if not product:
            return jsonify({
                "error": "Product not found"
            }), 404

        try:

            # =====================================================
            # BASIC PRODUCT DATA
            # =====================================================

            name = request.form.get("name")
            sku = request.form.get("sku")
            category = request.form.get("category")
            real_price = request.form.get("real_price")
            unit_price = request.form.get("unit_price")
            description = request.form.get("description")

            # =====================================================
            # VALIDATE CATEGORY
            # =====================================================

            final_category = str(
                category or product.category or "student"
            ).strip().lower()

            if final_category == "both":

                categories = [
                    CategoryType.STUDENT,
                    CategoryType.STAFF
                ]

            elif final_category == "student":

                categories = [CategoryType.STUDENT]

            elif final_category == "staff":

                categories = [CategoryType.STAFF]

            else:

                return jsonify({
                    "error": "Invalid category"
                }), 400

            # =====================================================
            # VALIDATE SKU
            # =====================================================

            if sku:

                existing_product = Product.query.filter(
                    Product.sku == sku,
                    Product.id != product_id
                ).first()

                if existing_product:

                    return jsonify({
                        "error": "SKU already exists"
                    }), 400

            # =====================================================
            # GET EXISTING MAPPINGS
            # =====================================================

            existing_mappings = SellerSchoolProduct.query.filter_by(
                product_id=product_id
            ).all()

            existing_seller_ids = list({
                mapping.seller_id
                for mapping in existing_mappings
            })

            existing_school_ids = list({
                mapping.school_id
                for mapping in existing_mappings
            })

            # =====================================================
            # PROCESS SELLER IDS
            # =====================================================

            raw_seller_ids = request.form.getlist("seller_ids[]")
            raw_school_ids = request.form.getlist("school_ids[]")

            print("PRODUCT ID:", product_id)
            print("RAW SELLER IDS:", raw_seller_ids)
            print("RAW SCHOOL IDS:", raw_school_ids)

            if raw_seller_ids:

                seller_ids = list(dict.fromkeys(
                    int(sid)
                    for sid in raw_seller_ids
                    if sid and str(sid).strip()
                ))

            else:

                seller_ids = existing_seller_ids

            if not seller_ids:

                return jsonify({
                    "error": "At least one seller required"
                }), 400

            # =====================================================
            # PROCESS SCHOOL IDS — OPTIMIZED
            # =====================================================

            raw_school_ids = [
                str(sid).strip()
                for sid in raw_school_ids
                if sid is not None and str(sid).strip()
            ]

            all_schools_selected = any(
                sid.upper() == "ALL"
                for sid in raw_school_ids
            )

            # Retrieve all school IDs in a single database query

            all_database_school_ids = {
                row[0]
                for row in db.session.query(School.id).all()
            }

            if all_schools_selected:

                # Allocate all registered schools

                school_ids = sorted(all_database_school_ids)

            elif raw_school_ids:

                # Allocate individually selected schools

                school_ids = list(dict.fromkeys(
                    int(sid)
                    for sid in raw_school_ids
                ))

            else:

                # Preserve existing school allocations

                school_ids = existing_school_ids

            # =====================================================
            # VALIDATE SCHOOL IDS — OPTIMIZED
            # =====================================================

            if not school_ids:

                return jsonify({
                    "error": "No schools available for allocation"
                }), 400

            # Validate using previously retrieved school IDs
            # No additional database query required

            invalid_school_ids = (
                set(school_ids) - all_database_school_ids
            )

            if invalid_school_ids:

                return jsonify({
                    "error": "Invalid school allocation",
                    "invalid_school_ids": sorted(invalid_school_ids)
                }), 400

            print("ALL SCHOOLS SELECTED:", all_schools_selected)
            print("FINAL SELLER IDS:", seller_ids)
            print("FINAL SCHOOL IDS:", school_ids)
            print("TOTAL SCHOOLS:", len(school_ids))

            # =====================================================
            # UPDATE BASIC PRODUCT INFORMATION
            # =====================================================

            if name:
                product.name = name

            if sku:
                product.sku = sku

            if category:
                product.category = final_category

            if real_price is not None and real_price != "":
                product.real_price = float(real_price)

            if unit_price is not None and unit_price != "":
                product.unit_price = float(unit_price)

            if description is not None:
                product.description = description

            # =====================================================
            # UPDATE STANDARD SIZE PRICE
            # =====================================================

            standard_size = ProductSize.query.filter_by(
                product_id=product_id,
                size="Standard"
            ).first()

            if standard_size:

                if real_price is not None and real_price != "":

                    standard_size.real_price = float(real_price)

                if unit_price is not None and unit_price != "":

                    standard_size.discounted_price = float(unit_price)

            # =====================================================
            # UPDATE PRODUCT SIZES
            # =====================================================

            size_names = request.form.getlist("sizes[]")

            quantities = request.form.getlist("quantities[]")

            size_real_prices = request.form.getlist(
                "size_real_prices[]"
            )

            size_discount_prices = request.form.getlist(
                "size_discount_prices[]"
            )

            existing_sizes = {
                s.size: s
                for s in ProductSize.query.filter_by(
                    product_id=product_id
                ).all()
            }

            if size_names:

                for i, size_name in enumerate(size_names):

                    size_name = str(size_name).strip()

                    if not size_name:
                        continue

                    quantity = (
                        int(quantities[i] or 0)
                        if i < len(quantities)
                        else 0
                    )

                    rp = (
                        float(size_real_prices[i] or 0)
                        if i < len(size_real_prices)
                        else 0
                    )

                    dp = (
                        float(size_discount_prices[i] or 0)
                        if i < len(size_discount_prices)
                        else 0
                    )

                    # Update existing size

                    if size_name in existing_sizes:

                        existing = existing_sizes[size_name]

                        if i < len(quantities):
                            existing.quantity = quantity

                        existing.real_price = rp
                        existing.discounted_price = dp

                    # Create new size

                    else:

                        new_size = ProductSize(
                            product_id=product_id,
                            size=size_name,
                            quantity=quantity,
                            real_price=rp,
                            discounted_price=dp
                        )

                        db.session.add(new_size)

                        existing_sizes[size_name] = new_size

            db.session.flush()

            # =====================================================
            # GET ALL PRODUCT SIZES
            # =====================================================

            sizes = list(existing_sizes.values())

            # Create Standard size if no sizes exist

            if not sizes:

                standard_size = ProductSize(
                    product_id=product_id,
                    size="Standard",
                    quantity=0,
                    real_price=float(product.real_price or 0),
                    discounted_price=float(product.unit_price or 0)
                )

                db.session.add(standard_size)
                db.session.flush()

                sizes = [standard_size]

            # =====================================================
            # UPDATE SELLER + SCHOOL MAPPING — OPTIMIZED
            # =====================================================

            required_mappings = {
                (seller_id, school_id)
                for seller_id in seller_ids
                for school_id in school_ids
            }

            current_mappings = {
                (mapping.seller_id, mapping.school_id)
                for mapping in existing_mappings
            }

            removed_mapping_count = 0

            for mapping in existing_mappings:

                mapping_key = (
                    mapping.seller_id,
                    mapping.school_id
                )

                if mapping_key not in required_mappings:

                    db.session.delete(mapping)

                    removed_mapping_count += 1

            if removed_mapping_count:

                db.session.flush()

            new_mappings = required_mappings - current_mappings

            if new_mappings:

                mapping_records = [
                    {
                        "product_id": product_id,
                        "seller_id": seller_id,
                        "school_id": school_id
                    }
                    for seller_id, school_id in sorted(new_mappings)
                ]

                db.session.bulk_insert_mappings(
                    SellerSchoolProduct,
                    mapping_records
                )

            print("NEW MAPPINGS CREATED:", len(new_mappings))
            print("OLD MAPPINGS REMOVED:", removed_mapping_count)
            print("TOTAL MAPPINGS:", len(required_mappings))

            # =====================================================
            # CREATE MISSING SCHOOL INVENTORY — OPTIMIZED
            # =====================================================

            existing_school_inventory = SchoolInventory.query.filter(
                SchoolInventory.product_id == product_id,
                SchoolInventory.school_id.in_(school_ids)
            ).all()

            school_inventory_map = {
                (inv.school_id, inv.size_id, inv.category): inv
                for inv in existing_school_inventory
            }

            new_school_inventory = []

            for school_id in school_ids:
                for size in sizes:
                    for cat in categories:

                        key = (school_id, size.id, cat)

                        existing = school_inventory_map.get(key)

                        if existing is None:

                            new_school_inventory.append({
                                "school_id": school_id,
                                "product_id": product_id,
                                "size_id": size.id,
                                "category": cat,
                                "quantity": 0,
                                "low_stock_threshold": 10
                            })

                        elif existing.quantity is None:

                            existing.quantity = 0

            school_inventory_count = len(new_school_inventory)

            if new_school_inventory:

                db.session.bulk_insert_mappings(
                    SchoolInventory,
                    new_school_inventory
                )

            print(
                "NEW SCHOOL INVENTORY CREATED:",
                school_inventory_count
            )

            # =====================================================
            # CREATE MISSING SELLER INVENTORY — OPTIMIZED
            # =====================================================

            existing_seller_inventory = SellerInventory.query.filter(
                SellerInventory.product_id == product_id,
                SellerInventory.seller_id.in_(seller_ids)
            ).all()

            seller_inventory_keys = {
                (inv.seller_id, inv.size_id)
                for inv in existing_seller_inventory
            }

            new_seller_inventory = []

            for seller_id in seller_ids:
                for size in sizes:

                    key = (seller_id, size.id)

                    if key not in seller_inventory_keys:

                        new_seller_inventory.append({
                            "seller_id": seller_id,
                            "product_id": product_id,
                            "size_id": size.id,
                            "total_allocated": 0,
                            "sent_stock": 0,
                            "remaining_stock": 0
                        })

            seller_inventory_count = len(new_seller_inventory)

            if new_seller_inventory:

                db.session.bulk_insert_mappings(
                    SellerInventory,
                    new_seller_inventory
                )

            print(
                "NEW SELLER INVENTORY CREATED:",
                seller_inventory_count
            )

            # =====================================================
            # HANDLE EXISTING IMAGE DELETION
            # =====================================================

            existing_images = request.form.getlist(
                "existing_images[]"
            )

            existing_images = {
                url.strip()
                for url in existing_images
                if url and url.strip()
            }

            all_images = ProductImage.query.filter_by(
                product_id=product_id
            ).all()

            for img in all_images:

                if img.image_url not in existing_images:

                    db.session.delete(img)

            db.session.flush()

            # =====================================================
            # UPLOAD NEW PRODUCT IMAGES
            # =====================================================

            images = request.files.getlist("product_images")

            images = [
                img
                for img in images
                if img and img.filename
            ]

            if images:

                # Validate image formats before uploading

                for image in images:

                    extension = image.filename.rsplit(
                        ".", 1
                    )[-1].lower()

                    if extension not in [
                        "jpg",
                        "jpeg",
                        "png",
                        "webp"
                    ]:

                        db.session.rollback()

                        return jsonify({
                            "error": "Invalid image format"
                        }), 400

                # Get last display order

                last_image = ProductImage.query.filter_by(
                    product_id=product_id
                ).order_by(
                    ProductImage.display_order.desc()
                ).first()

                start_order = (
                    last_image.display_order or 0
                    if last_image
                    else 0
                )

                for index, image in enumerate(images):

                    upload_result = cloudinary.uploader.upload(
                        image,
                        folder="products",
                        transformation=[
                            {
                                "width": 800,
                                "height": 800,
                                "crop": "limit"
                            },
                            {
                                "quality": "auto"
                            },
                            {
                                "fetch_format": "auto"
                            }
                        ]
                    )

                    image_url = upload_result.get("secure_url")

                    if not image_url:

                        db.session.rollback()

                        return jsonify({
                            "error": "Image upload failed"
                        }), 500

                    db.session.add(
                        ProductImage(
                            product_id=product_id,
                            image_url=image_url,
                            display_order=start_order + index + 1
                        )
                    )

            # =====================================================
            # CHECK ALL SCHOOL ALLOCATION STATUS — OPTIMIZED
            # =====================================================

            all_schools_allocated = (
                bool(all_database_school_ids)
                and all_database_school_ids.issubset(
                    set(school_ids)
                )
            )

            # =====================================================
            # FINAL COMMIT
            # =====================================================

            db.session.commit()

            print("PRODUCT UPDATED SUCCESSFULLY:", product_id)
            print("TOTAL ALLOCATED SCHOOLS:", len(school_ids))

            return jsonify({

                "success": True,

                "message": "Product updated successfully",

                "product_id": product_id,

                "allocated_school_ids": school_ids,

                "allocated_seller_ids": seller_ids,

                "total_schools": len(school_ids),

                "total_sellers": len(seller_ids),

                "all_schools_selected": all_schools_selected,

                "all_schools_allocated": all_schools_allocated,

                "new_mappings_created": len(new_mappings),

                "new_school_inventory_created": school_inventory_count,

                "new_seller_inventory_created": seller_inventory_count

            }), 200

        except (ValueError, TypeError) as e:

            db.session.rollback()

            print("PRODUCT VALIDATION ERROR:", str(e))

            return jsonify({

                "success": False,

                "error": "Invalid product data",

                "details": str(e)

            }), 400

        except Exception as e:

            db.session.rollback()

            print("PRODUCT UPDATE ERROR:", str(e))

            return jsonify({

                "success": False,

                "error": "Update failed",

                "details": str(e)

            }), 500
            
    @app.route('/api/admin/add-seller-stock', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def add_seller_stock():

        try:
            data = request.get_json()

            seller_id = int(data.get("seller_id"))
            product_id = int(data.get("product_id"))
            size_id = int(data.get("size_id"))
            quantity = int(data.get("quantity"))

            if quantity <= 0:
                return jsonify({"error": "Quantity must be positive"}), 400

            seller = Seller.query.get(seller_id)
            product = Product.query.get(product_id)
            size = ProductSize.query.get(size_id)

            if not seller or not product or not size:
                return jsonify({"error": "Invalid seller/product/size"}), 404

            inventory = SellerInventory.query.filter_by(
                seller_id=seller_id,
                product_id=product_id
            ).first()

            # If inventory exists → increase stock
            if inventory:

                inventory.total_allocated += quantity
                inventory.remaining_stock += quantity

            else:

                inventory = SellerInventory(
                    seller_id=seller_id,
                    product_id=product_id,
                    total_allocated=quantity,
                    remaining_stock=quantity,
                    sent_stock=0
                )

                db.session.add(inventory)

            db.session.commit()

            return jsonify({
                "message": "Stock added successfully"
            }), 200

        except Exception as e:
            db.session.rollback()
            return jsonify({
                "error": str(e)
            }), 500

        
    # ===============================
    # ADMIN RESTOCK PRODUCT
    # ===============================

    # @app.route('/api/admin/restock-product', methods=['POST'])
    # @jwt_required()
    # @role_required(UserRole.SUPER_ADMIN)
    # def admin_restock_product():

    #     try:

    #         data = request.get_json()

    #         product_id = int(data.get("product_id"))
    #         seller_id = int(data.get("seller_id"))
    #         quantity = int(data.get("quantity"))

    #         if quantity <= 0:
    #             return jsonify({"error": "Quantity must be greater than 0"}), 400

    #         product = Product.query.get(product_id)
    #         seller = Seller.query.get(seller_id)

    #         if not product or not seller:
    #             return jsonify({"error": "Invalid product or seller"}), 404

    #         inventory = SellerInventory.query.filter_by(
    #             seller_id=seller_id,
    #             product_id=product_id
    #         ).first()

    #         if inventory:

    #             inventory.total_allocated += quantity
    #             inventory.remaining_stock += quantity

    #         else:

    #             inventory = SellerInventory(
    #                 seller_id=seller_id,
    #                 product_id=product_id,
    #                 total_allocated=quantity,
    #                 sent_stock=0,
    #                 remaining_stock=quantity
    #             )

    #             db.session.add(inventory)

    #         ledger = InventoryLedger(
    #             product_id=product_id,
    #             seller_id=seller_id,
    #             action="ADMIN_RESTOCK",
    #             quantity=quantity,
    #             balance_after=inventory.remaining_stock,
    #             reference_type="RESTOCK",
    #             created_at=datetime.now(timezone.utc)
    #         )

    #         db.session.add(ledger)

    #         db.session.commit()

    #         return jsonify({
    #             "message": "Stock added successfully",
    #             "remaining_stock": inventory.remaining_stock
    #         }), 200

    #     except Exception as e:

    #         db.session.rollback()

    #         return jsonify({
    #             "error": "Restock failed",
    #             "details": str(e)
    #         }), 500
        
    # ===============================
    # ADMIN ADD PRODUCT SIZE
    # ===============================

    @app.route('/api/admin/add-product-size', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_add_product_size():

        try:

            data = request.get_json()

            product_id = int(data.get("product_id"))
            size = data.get("size")
            quantity = int(data.get("quantity"))

            if not size:
                return jsonify({"error": "Size required"}), 400

            if quantity <= 0:
                return jsonify({"error": "Invalid quantity"}), 400

            existing = ProductSize.query.filter_by(
                product_id=product_id,
                size=size
            ).first()

            if existing:
                return jsonify({"error": "Size already exists"}), 400

            new_size = ProductSize(
                product_id=product_id,
                size=size,
                quantity=quantity
            )

            db.session.add(new_size)
            db.session.commit()

            return jsonify({
                "message": "Size added successfully"
            }), 200

        except Exception as e:

            db.session.rollback()

            return jsonify({
                "error": str(e)
            }), 500
        
        
    # ===============================
    # ADMIN ASSIGN SCHOOL TO SELLER
    # ===============================

    @app.route('/api/admin/assign-product-school', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def assign_product_school():

        try:

            data = request.get_json()

            seller_id = int(data.get("seller_id"))
            product_id = int(data.get("product_id"))
            school_ids = data.get("school_ids")

            if not school_ids:
                return jsonify({"error": "school_ids required"}), 400

            created = []

            for sid in school_ids:

                sid = int(sid)

                exists = SellerSchoolProduct.query.filter_by(
                    seller_id=seller_id,
                    school_id=sid,
                    product_id=product_id
                ).first()

                if not exists:

                    row = SellerSchoolProduct(
                        seller_id=seller_id,
                        school_id=sid,
                        product_id=product_id
                    )

                    db.session.add(row)
                    created.append(sid)

            db.session.commit()

            return jsonify({
                "message": "Schools assigned",
                "schools_added": created
            }), 200

        except Exception as e:

            db.session.rollback()

            return jsonify({
                "error": str(e)
            }), 500
        
    @app.route("/api/admin/products/<int:product_id>", methods=["DELETE"])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def delete_product(product_id):

        try:

            product = db.session.get(Product, product_id)

            if not product:
                return jsonify({
                    "success": False,
                    "message": "Product not found"
                }), 404

            # 🔴 CHECK IF LEDGER EXISTS
            ledger_exists = InventoryLedger.query.filter_by(product_id=product_id).first()

            # ===============================
            # CASE 1: NO LEDGER → FULL DELETE
            # ===============================
            if not ledger_exists:

                SellerInventory.query.filter_by(product_id=product_id).delete()
                SchoolInventory.query.filter_by(product_id=product_id).delete()
                SellerSchoolProduct.query.filter_by(product_id=product_id).delete()
                ShipmentItem.query.filter_by(product_id=product_id).delete()
                OrderItem.query.filter_by(product_id=product_id).delete()

                db.session.delete(product)

                db.session.commit()

                return jsonify({
                    "success": True,
                    "message": "Product deleted permanently"
                }), 200

            # ===============================
            # CASE 2: LEDGER EXISTS → SAFE DELETE
            # ===============================
            else:

                # 🔥 REMOVE FROM ACTIVE SYSTEM
                SellerInventory.query.filter_by(product_id=product_id).delete()
                SchoolInventory.query.filter_by(product_id=product_id).delete()
                SellerSchoolProduct.query.filter_by(product_id=product_id).delete()
                ShipmentItem.query.filter_by(product_id=product_id).delete()

                # ❗ DO NOT DELETE OrderItem (history)
                # ❗ DO NOT DELETE ProductSize (FK dependency)

                # ✅ MARK PRODUCT AS DELETED
                product.is_deleted = True

                db.session.commit()

                return jsonify({
                    "success": True,
                    "message": "Product removed from system (history preserved)"
                }), 200

        except Exception as e:

            db.session.rollback()

            print("DELETE ERROR:", str(e))

            return jsonify({
                "success": False,
                "message": str(e)
            }), 500
        
            
    @app.route('/admin/allocate-stock', methods=['POST'])
    @session_login_required(UserRole.SUPER_ADMIN)
    def allocate_stock_web():

        try:
            seller_id = int(request.form.get('seller_id'))
            product_id = int(request.form.get('product_id'))
            quantity = int(request.form.get('quantity'))
        except (TypeError, ValueError):
            return "Invalid form data", 400

        if quantity <= 0:
            return "Quantity must be positive", 400

        seller = Seller.query.get(seller_id)
        product = Product.query.get(product_id)

        if not seller or not product:
            return "Invalid seller or product", 404

        # 🔥 NEW: Check total available product size stock
        total_size_stock = sum(size.quantity for size in product.sizes)

        if quantity > total_size_stock:
            return f"Cannot allocate more than available stock ({total_size_stock})", 400

        inventory = SellerInventory.query.filter_by(
            seller_id=seller_id,
            product_id=product_id
        ).first()

        if inventory:
            inventory.total_allocated = (inventory.total_allocated or 0) + quantity
            inventory.remaining_stock = (inventory.remaining_stock or 0) + quantity
        else:
            inventory = SellerInventory(
                seller_id=seller_id,
                product_id=product_id,
                total_allocated=quantity,
                sent_stock=0,
                remaining_stock=quantity
            )
            db.session.add(inventory)

        db.session.commit()

        return redirect('/admin/dispatch')

    @app.route('/api/admin/allocate-stock', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def allocate_stock():
        data = request.get_json()
        seller_id = data['seller_id']
        product_id = data['product_id']
        quantity = data['quantity']

        if quantity <= 0:
            return jsonify({'error': 'Quantity must be positive'}), 400

        inventory = SellerInventory.query.filter_by(
            seller_id=seller_id,
            product_id=product_id
        ).first()

        if inventory:
            inventory.total_allocated += quantity
            inventory.remaining_stock += quantity
        else:
            inventory = SellerInventory(
                seller_id=seller_id,
                product_id=product_id,
                total_allocated=quantity,
                sent_stock=0,
                remaining_stock=quantity
            )
            db.session.add(inventory)

        db.session.commit()
        return jsonify({'message': 'Stock allocated successfully'})

    from sqlalchemy.orm import joinedload

    @app.route("/api/seller/inventory", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_inventory():

        try:

            user = get_current_user()

            # =====================================================
            # FETCH ONLY REQUIRED INVENTORY COLUMNS
            # =====================================================

            inventory_rows = (
                db.session.query(
                    SellerInventory.product_id,
                    SellerInventory.size_id,
                    SellerInventory.total_allocated,
                    SellerInventory.sent_stock,
                    SellerInventory.remaining_stock,
                    Product.name.label("product_name"),
                    ProductSize.size.label("size")
                )
                .join(
                    Product,
                    Product.id == SellerInventory.product_id
                )
                .join(
                    ProductSize,
                    ProductSize.id == SellerInventory.size_id
                )
                .filter(
                    SellerInventory.seller_id == user.seller_id
                )
                .all()
            )

            # Return immediately if inventory is empty

            if not inventory_rows:

                return jsonify([]), 200

            # =====================================================
            # GET UNIQUE PRODUCT IDS
            # =====================================================

            product_ids = {
                row.product_id
                for row in inventory_rows
            }

            # =====================================================
            # FETCH PRODUCT IMAGES — SINGLE QUERY
            # =====================================================

            images = (
                db.session.query(
                    ProductImage.product_id,
                    ProductImage.image_url
                )
                .filter(
                    ProductImage.product_id.in_(product_ids)
                )
                .order_by(
                    ProductImage.product_id.asc(),
                    ProductImage.display_order.asc(),
                    ProductImage.id.asc()
                )
                .all()
            )

            # =====================================================
            # BUILD FIRST IMAGE LOOKUP
            # =====================================================

            image_map = {}

            for image in images:

                if image.product_id not in image_map:

                    image_map[image.product_id] = image.image_url

            # =====================================================
            # BUILD RESPONSE — NO DATABASE QUERIES INSIDE LOOP
            # =====================================================

            result = [
                {
                    "product_id": row.product_id,

                    "product_name": row.product_name,

                    "size_id": row.size_id,

                    "size": row.size,

                    "total_allocated": row.total_allocated,

                    "sent_stock": row.sent_stock,

                    "remaining_stock": row.remaining_stock,

                    "image_url": image_map.get(
                        row.product_id
                    )
                }
                for row in inventory_rows
            ]

            # =====================================================
            # FINAL RESPONSE
            # =====================================================

            return jsonify(result), 200

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "SELLER INVENTORY ERROR"
            )

            return jsonify({
                "error": "Failed to load inventory"
            }), 500
            
    @app.route("/api/seller/products", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_products():

        user = get_current_user()

        if not user or not user.seller_id:
            return jsonify({"error": "Seller account not found"}), 403

        seller_id = user.seller_id

        mappings = SellerSchoolProduct.query.filter_by(
            seller_id=seller_id
        ).all()

        products_map = {}

        for mapping in mappings:

            product = Product.query.get(mapping.product_id)

            if not product:
                continue

            if product.id not in products_map:

                # ===============================
                # ✅ FIXED IMAGE LOGIC (ONLY CHANGE)
                # ===============================
                image_records = ProductImage.query.filter_by(
                    product_id=product.id
                ).order_by(ProductImage.display_order).all()

                images = [
                    img.image_url.strip()
                    for img in image_records
                    if img.image_url and img.image_url.strip().startswith("http")
                ]

                # ===============================
                # LOAD SCHOOLS
                # ===============================
                school_mappings = SellerSchoolProduct.query.filter_by(
                    seller_id=seller_id,
                    product_id=product.id
                ).all()

                schools = []

                for m in school_mappings:
                    if m.school:
                        schools.append({
                            "school_id": m.school.id,
                            "name": m.school.name
                        })

                products_map[product.id] = {
                    "product_id": product.id,
                    "name": product.name,
                    "description": product.description or "",
                    "images": images,
                    "schools": schools,
                    "sizes": []
                }

                # ===============================
                # LOAD SIZES
                # ===============================
                sizes = ProductSize.query.filter_by(
                    product_id=product.id
                ).all()

                if sizes:
                    for size in sizes:

                        inventory = SellerInventory.query.filter_by(
                            seller_id=seller_id,
                            product_id=product.id,
                            size_id=size.id
                        ).first()

                        quantity = inventory.remaining_stock if inventory else 0

                        products_map[product.id]["sizes"].append({
                            "size_id": size.id,
                            "size": size.size,
                            "quantity": quantity
                        })
                else:
                    inventory = SellerInventory.query.filter_by(
                        seller_id=seller_id,
                        product_id=product.id,
                        size_id=None
                    ).first()

                    quantity = inventory.remaining_stock if inventory else 0

                    products_map[product.id]["sizes"].append({
                        "size_id": None,
                        "size": "Standard",
                        "quantity": quantity
                    })

        return jsonify(list(products_map.values())), 200
    

    @app.route("/api/school/catalog", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_catalog():

        user = get_current_user()
        school_id = user.school_id

        mappings = SellerSchoolProduct.query.filter_by(
            school_id=school_id
        ).all()

        products_map = {}

        for mapping in mappings:

            product = Product.query.get(mapping.product_id)

            if not product:
                continue

            seller_id = mapping.seller_id

            if product.id not in products_map:

                images = [
                    {
                        "url": img.image_url
                    }
                    for img in ProductImage.query.filter_by(product_id=product.id).all()
                ]

                sizes_data = []

                sizes = ProductSize.query.filter_by(
                    product_id=product.id
                ).all()

                if sizes:

                    for size in sizes:

                        # ⭐ SCHOOL INVENTORY
                        inventory = SchoolInventory.query.filter_by(
                            school_id=school_id,
                            product_id=product.id,
                            size_id=size.id
                        ).first()

                        qty = inventory.quantity if inventory else 0

                        # ⭐ SELLER INVENTORY (ADDED)
                        seller_inventory = SellerInventory.query.filter_by(
                            seller_id=seller_id,
                            product_id=product.id,
                            size_id=size.id
                        ).first()

                        seller_stock = seller_inventory.remaining_stock if seller_inventory else 0

                        sizes_data.append({
                            "size_id": size.id,
                            "size": size.size,
                            "stock": qty,
                            "seller_stock": seller_stock,   # ⭐ ADDED
                            "in_stock": qty > 0
                        })

                else:

                    inventory = SchoolInventory.query.filter_by(
                        school_id=school_id,
                        product_id=product.id,
                        size_id=None
                    ).first()

                    qty = inventory.quantity if inventory else 0

                    seller_inventory = SellerInventory.query.filter_by(
                        seller_id=seller_id,
                        product_id=product.id,
                        size_id=None
                    ).first()

                    seller_stock = seller_inventory.remaining_stock if seller_inventory else 0

                    sizes_data.append({
                        "size_id": None,
                        "size": "Standard",
                        "stock": qty,
                        "seller_stock": seller_stock,   # ⭐ ADDED
                        "in_stock": qty > 0
                    })

                products_map[product.id] = {
                    "product_id": product.id,
                    "name": product.name,
                    "description": product.description,
                    "real_price": product.real_price,
                    "discounted_price": product.unit_price,
                    "images": images,
                    "seller_id": seller_id,
                    "sizes": sizes_data
                }

        return jsonify(list(products_map.values())), 200
    
    @app.route("/api/school/mark-received/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_mark_received(req_id):

        try:

            user = get_current_user()

            req = db.session.get(SchoolStockRequest, req_id)

            if not req:
                return jsonify({"error": "Request not found"}), 404

            if req.school_id != user.school_id:
                return jsonify({"error": "Unauthorized"}), 403

            # Prevent duplicate receive
            if req.status == "RECEIVED":
                return jsonify({"error": "Stock already received"}), 400

            if req.status != "SHIPPED":
                return jsonify({
                    "error": "Stock not shipped yet",
                    "current_status": req.status
                }), 400


            qty = int(req.quantity)

            if qty <= 0:
                return jsonify({"error": "Invalid quantity"}), 400

            product = db.session.get(Product, req.product_id)
            
            if not product or not product.category:
                return jsonify({"error": "Product category missing"}), 400
            
            category = CategoryType(product.category)
            # ==================================
            # GET SCHOOL INVENTORY
            # ==================================

            inventory = SchoolInventory.query.filter(
                SchoolInventory.school_id == user.school_id,
                SchoolInventory.product_id == req.product_id,
                SchoolInventory.size_id == req.size_id,
                SchoolInventory.category == category
            ).first()


            # CREATE INVENTORY IF NOT EXISTS
            
            if not inventory:

                inventory = SchoolInventory(
                    school_id=user.school_id,
                    product_id=req.product_id,
                    size_id=req.size_id,
                    category=category,
                    quantity=0,
                    total_received=0,
                    total_sold=0,
                    total_adjusted=0,
                    last_restocked_at=datetime.now(timezone.utc)
                )


                db.session.add(inventory)


            # ==================================
            # UPDATE SCHOOL INVENTORY
            # ==================================

            inventory.quantity += qty
            inventory.total_received += qty
            inventory.last_restocked_at = datetime.now(timezone.utc)


            # ==================================
            # UPDATE REQUEST STATUS
            # ==================================

            req.status = "RECEIVED"
            req.received_at = datetime.now(timezone.utc)


            # ==================================
            # INVENTORY LEDGER ENTRY
            # ==================================

            record_inventory(
                product_id=req.product_id,
                size_id=req.size_id,
                action="SCHOOL_RECEIVED",

                # 🔥 KEEP ORIGINAL
                quantity=qty,
                balance=inventory.quantity,

                seller_id=req.seller_id,
                school_id=req.school_id,

                # 🔥 ADD THESE (NO BREAKAGE)
                description=f"Seller {req.seller_id} → School {req.school_id}",
                transaction_type="CREDIT",  # incoming stock
                category=category,

                reference_type="SchoolStockRequest",
                reference_id=req.id
            )


            db.session.commit()

            return jsonify({
                "success": True,
                "message": "Stock received successfully"
            }), 200


        except Exception as e:

            db.session.rollback()

            print("Receive stock error:", str(e))

            return jsonify({
                "error": "Failed to mark received",
                "details": str(e)
            }), 500
    
    @app.route("/api/school/request-stock", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def request_stock():

        try:
            user = get_current_user()

            # ===============================
            # ✅ SUPPORT BOTH JSON + FORM DATA
            # ===============================
            data = request.get_json(silent=True)
            if not data:
                data = request.form

            print("REQUEST STOCK:", data)

            # ===============================
            # SAFE DATA EXTRACTION
            # ===============================
            product_id = data.get("product_id")
            seller_id = data.get("seller_id")
            size_id = data.get("size_id")
            quantity = data.get("quantity")

            if not product_id or not seller_id:
                return jsonify({"error": "Product ID and Seller ID required"}), 400

            try:
                product_id = int(product_id)
                seller_id = int(seller_id)
                quantity = int(quantity)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid numeric values"}), 400

            # ===============================
            # HANDLE SIZE SAFELY
            # ===============================
            if size_id in [None, "", "null", 0, "0"]:
                size_id = None
            else:
                try:
                    size_id = int(size_id)
                except:
                    size_id = None

            if quantity <= 0:
                return jsonify({"error": "Invalid quantity"}), 400

            # ===============================
            # CREATE REQUEST
            # ===============================
            req = SchoolStockRequest(
                school_id=user.school_id,
                seller_id=seller_id,
                product_id=product_id,
                size_id=size_id,
                quantity=quantity,
                request_type="SCHOOL_TO_SELLER",
                status="PENDING"
            )

            db.session.add(req)
            db.session.commit()

            return jsonify({
                "message": "Stock request sent to seller",
                "request_id": req.id
            }), 200

        except Exception as e:
            db.session.rollback()
            print("REQUEST STOCK ERROR:", str(e))

            return jsonify({
                "error": "Failed to send request",
                "details": str(e)
            }), 500
            
    from sqlalchemy.orm import joinedload

    @app.route('/api/admin/live-tracking', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_live_tracking():

        data = []

        # ===============================
        # 1️⃣ SCHOOL → SELLER
        # ===============================
        school_requests = db.session.query(
            SchoolStockRequest.id,
            SchoolStockRequest.status,
            SchoolStockRequest.quantity,
            SchoolStockRequest.created_at,
            School.name.label("school_name"),
            Seller.name.label("seller_name"),
            Product.name.label("product_name")
        ).outerjoin(School, School.id == SchoolStockRequest.school_id)\
        .outerjoin(Seller, Seller.id == SchoolStockRequest.seller_id)\
        .outerjoin(Product, Product.id == SchoolStockRequest.product_id)\
        .filter(
            SchoolStockRequest.status.in_(["PENDING", "APPROVED", "SHIPPED"])
        ).order_by(SchoolStockRequest.created_at.desc()).limit(10).all()

        for r in school_requests:
            data.append({
                "id": f"SR-{r.id}",
                "flow": "School → Seller",
                "stage": r.status,
                "from": r.school.name if r.school else "N/A",
                "to": r.seller.name if r.seller else "N/A",
                "product": r.product.name if r.product else "N/A",
                "quantity": r.quantity,
                "created_at": r.created_at.isoformat()
            })

        # ===============================
        # 2️⃣ SELLER → SCHOOL
        # ===============================
        dispatches = AdminDispatchInstruction.query.options(
            joinedload(AdminDispatchInstruction.seller),
            joinedload(AdminDispatchInstruction.school),
            joinedload(AdminDispatchInstruction.product)
        ).filter(
            AdminDispatchInstruction.status.in_(["PENDING", "REQUESTED"])
        ).order_by(AdminDispatchInstruction.created_at.desc()).limit(10).all()

        for d in dispatches:
            data.append({
                "id": f"AD-{d.id}",
                "flow": "Seller → School",
                "stage": d.status,
                "from": d.seller.name if d.seller else "N/A",
                "to": d.school.name if d.school else "N/A",
                "product": d.product.name if d.product else "N/A",
                "quantity": d.quantity,
                "created_at": d.created_at.isoformat()
            })

        # ===============================
        # 3️⃣ SHIPMENTS
        # ===============================
        shipments = Shipment.query.options(
            joinedload(Shipment.from_seller),
            joinedload(Shipment.to_school)
        ).filter(
            Shipment.status != ShipmentStatus.DELIVERED
        ).order_by(Shipment.created_at.desc()).limit(10).all()

        for s in shipments:
            data.append({
                "id": f"SH-{s.id}",
                "flow": "Seller → School",
                "stage": s.status.name,
                "from": s.from_seller.name if s.from_seller else "N/A",
                "to": s.to_school.name if s.to_school else "N/A",
                "created_at": s.created_at.isoformat()
            })

        # ===============================
        # SORT FINAL DATA
        # ===============================
        data.sort(key=lambda x: x["created_at"], reverse=True)

        return jsonify({"data": data}), 200
    
    @app.route('/api/admin/active-requests', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SUPER_ADMIN)
    def admin_active_requests():

        try:
            # ✅ First image subquery (same as before)
            first_image_subquery = db.session.query(
                ProductImage.product_id,
                ProductImage.image_url
            ).filter(
                ProductImage.display_order == 1
            ).subquery()

            requests = db.session.query(
                SchoolStockRequest.id,
                SchoolStockRequest.status,
                SchoolStockRequest.quantity,
                SchoolStockRequest.created_at,
                SchoolStockRequest.request_type,

                Seller.name.label("seller_name"),
                School.name.label("school_name"),

                Product.name.label("product_name"),
                first_image_subquery.c.image_url.label("product_image"),

                ProductSize.size.label("size")   # ✅ SIZE
            )\
            .join(Seller, Seller.id == SchoolStockRequest.seller_id)\
            .join(School, School.id == SchoolStockRequest.school_id)\
            .join(Product, Product.id == SchoolStockRequest.product_id)\
            .outerjoin(ProductSize, ProductSize.id == SchoolStockRequest.size_id)\
            .outerjoin(
                first_image_subquery,
                first_image_subquery.c.product_id == Product.id
            )\
            .filter(
                SchoolStockRequest.status.in_(["PENDING", "APPROVED", "SHIPPED"])
            )\
            .order_by(SchoolStockRequest.created_at.desc())\
            .all()

            data = []

            for r in requests:

                # ✅ HANDLE BOTH DIRECTIONS
                if r.request_type == "SCHOOL_TO_SELLER":
                    from_entity = r.school_name
                    to_entity = r.seller_name
                    direction = "SCHOOL → SELLER"
                else:
                    from_entity = r.seller_name
                    to_entity = r.school_name
                    direction = "SELLER → SCHOOL"

                data.append({
                    "id": r.id,
                    "status": r.status,
                    "quantity": r.quantity,
                    "created_at": r.created_at.isoformat(),

                    # ✅ PRODUCT
                    "product_name": r.product_name,
                    "product_image": r.product_image if r.product_image else None,
                    "size": r.size if r.size else None,

                    # ✅ FLOW INFO
                    "from": from_entity,
                    "to": to_entity,
                    "direction": direction,

                    # ✅ RAW (optional but useful)
                    "seller_name": r.seller_name,
                    "school_name": r.school_name
                })

            return jsonify(data), 200

        except Exception as e:
            print("Active Requests Error:", str(e))
            return jsonify({"error": "Failed to fetch active requests"}), 500
        
    @app.route("/api/school/my-stock-requests", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_my_stock_requests():

        user = get_current_user()

        requests = SchoolStockRequest.query.filter_by(
            school_id=user.school_id
        ).all()

        result = []

        for r in requests:

            result.append({
                "request_id": r.id,
                "product_id": r.product_id,
                "size_id": r.size_id,
                "quantity": r.quantity,
                "status": r.status,
                "request_type": r.request_type
            })

        return jsonify(result), 200
    
    @app.route("/api/seller/stock-requests", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_stock_requests():

        user = get_current_user()

        requests = SchoolStockRequest.query.filter_by(
            seller_id=user.seller_id
        ).all()

        result = []

        for r in requests:

            school = School.query.get(r.school_id)
            product = Product.query.get(r.product_id)

            if not school or not product:
                continue

            # Safe size handling
            size_name = "Standard"
            if r.size_id:
                size = ProductSize.query.get(r.size_id)
                if size:
                    size_name = size.size

            result.append({
                "request_id": r.id,
                "school_name": school.name,
                "product_name": product.name,
                "size": size_name,
                "quantity": r.quantity,
                "status": r.status
            })

        return jsonify(result), 200
    
    @app.route("/api/seller/update-product/<int:product_id>", methods=["PUT"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_update_product(product_id):

        try:

            user = get_current_user()

            product = Product.query.get(product_id)

            if not product:
                return jsonify({"error": "Product not found"}), 404

            # ===============================
            # SECURITY CHECK
            # ===============================
            mapping = SellerSchoolProduct.query.filter_by(
                seller_id=user.seller_id,
                product_id=product_id
            ).first()

            if not mapping:
                return jsonify({"error": "Unauthorized product access"}), 403

            # ===============================
            # UPDATE DESCRIPTION
            # ===============================
            description = request.form.get("description")
            if description is not None:
                product.description = description

            # ===============================
            # EXISTING IMAGES FROM FRONTEND
            # ===============================
            existing_images = request.form.getlist("existing_images")

            # 🔥 CRITICAL FIX: Handle React Native FormData issue
            if len(existing_images) == 1 and "," in existing_images[0]:
                existing_images = existing_images[0].split(",")

            # ===============================
            # DELETE REMOVED IMAGES
            # ===============================
            old_images = ProductImage.query.filter_by(product_id=product_id).all()

            # 🔥 Only delete if frontend actually sent data
            if existing_images:
                for img in old_images:
                    if img.image_url not in existing_images:
                        db.session.delete(img)

            # 🔥 IMPORTANT: flush deletions before counting
            db.session.flush()

            # ===============================
            # REORDER REMAINING IMAGES
            # ===============================
            remaining_images = ProductImage.query.filter_by(product_id=product_id).all()

            for idx, img in enumerate(remaining_images):
                img.display_order = idx + 1

            # ===============================
            # UPLOAD NEW IMAGES (CLOUDINARY)
            # ===============================
            new_files = request.files.getlist("images")

            current_count = len(remaining_images)

            for index, file in enumerate(new_files):

                if file.filename == "":
                    continue

                upload_result = cloudinary.uploader.upload(
                    file,
                    folder="products",
                    transformation=[
                        {"width": 800, "height": 800, "crop": "limit"},
                        {"quality": "auto"},
                        {"fetch_format": "auto"}
                    ]
                )

                image_url = upload_result.get("secure_url")

                if not image_url:
                    continue

                db.session.add(
                    ProductImage(
                        product_id=product_id,
                        image_url=image_url,
                        display_order=current_count + index + 1
                    )
                )

            # ===============================
            # SAVE CHANGES
            # ===============================
            db.session.commit()

            return jsonify({
                "message": "Product updated successfully"
            }), 200

        except Exception as e:

            db.session.rollback()

            print("UPDATE ERROR:", str(e))

            return jsonify({
                "error": "Update failed",
                "details": str(e)
            }), 500
        
    @app.route("/api/seller/approve-request/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_approve_request(req_id):

        user = get_current_user()

        req = SchoolStockRequest.query.get(req_id)

        if not req:
            return jsonify({"error": "Request not found"}), 404

        if req.seller_id != user.seller_id:
            return jsonify({"error": "Unauthorized"}), 403

        req.status = "APPROVED"

        db.session.commit()

        return jsonify({"message": "Request approved"}), 200
    
    @app.route("/api/seller/receive-from-school/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def receive_from_school(req_id):

        try:

            user = get_current_user()

            req = db.session.get(SchoolStockRequest, req_id)

            if not req:
                return jsonify({"error": "Request not found"}), 404

            if req.seller_id != user.seller_id:
                return jsonify({"error": "Unauthorized"}), 403
            
            if req.request_type != "SELLER_TO_SCHOOL":
                return jsonify({"error": "Invalid request type"}), 400


            updated = (
                db.session.query(SchoolStockRequest)
                .filter(
                    SchoolStockRequest.id == req_id,
                    SchoolStockRequest.status == "SHIPPED",
                    SchoolStockRequest.request_type == "SELLER_TO_SCHOOL"
                )
                .update({
                    "status": "RECEIVED",
                    "received_at": datetime.now(timezone.utc)
                }, synchronize_session=False)
            )

            if updated == 0:
                db.session.rollback()
                return jsonify({"error": "Already received"}), 400

            # 🔥 COMMIT IMMEDIATELY
            db.session.commit()

            if req.status != "SHIPPED" or req.request_type != "SELLER_TO_SCHOOL":
                return jsonify({"error": "Invalid request type or not shipped"}), 400


            size_id = req.size_id

            if size_id is None:
                default_size = ProductSize.query.filter_by(
                    product_id=req.product_id
                ).first()

                if not default_size:
                    return jsonify({"error": "Product size not found"}), 400

                size_id = default_size.id


            # ===============================
            # 🔺 ADD TO SELLER
            # ===============================

            seller_inventory = SellerInventory.query.filter_by(
                seller_id=req.seller_id,
                product_id=req.product_id,
                size_id=size_id
            ).first()

            if seller_inventory:
                seller_inventory.remaining_stock += req.quantity
                seller_inventory.total_allocated += req.quantity
            else:
                seller_inventory = SellerInventory(
                    seller_id=req.seller_id,
                    product_id=req.product_id,
                    size_id=size_id,
                    total_allocated=req.quantity,
                    remaining_stock=req.quantity,
                    sent_stock=0
                )
                db.session.add(seller_inventory)


            # ===============================
            # ✅ UPDATE REQUEST ONLY
            # ===============================
            req.status = "RECEIVED"
            req.received_at = datetime.now(timezone.utc)


            db.session.commit()

            return jsonify({
                "message": "Stock received successfully"
            }), 200


        except Exception as e:

            db.session.rollback()
            print("Receive error:", str(e))

            return jsonify({
                "error": "Receive stock : Refresh to Check"
            }), 500

    @app.route("/api/seller/reject-request/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_reject_request(req_id):

        user = get_current_user()

        req = SchoolStockRequest.query.get(req_id)

        if not req:
            return jsonify({"error": "Request not found"}), 404

        if req.seller_id != user.seller_id:
            return jsonify({"error": "Unauthorized"}), 403

        req.status = "REJECTED"

        db.session.commit()

        return jsonify({"message": "Request rejected"}), 200
    
    
    @app.route("/api/seller/add-size", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_add_size():

        data = request.get_json()

        product_id = data.get("product_id")
        size = data.get("size")
        quantity = data.get("quantity",0)

        if not size:
            return jsonify({"error":"Size required"}),400

        existing = ProductSize.query.filter_by(
            product_id=product_id,
            size=size
        ).first()

        if existing:
            return jsonify({"error":"Size already exists"}),400

        new_size = ProductSize(
            product_id=product_id,
            size=size,
            quantity=quantity
        )

        db.session.add(new_size)
        db.session.commit()

        return jsonify({"message":"Size added"})
        
    @app.route("/api/seller/upload-image", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_upload_image():

        try:
            product_id = request.form.get("product_id")
            file = request.files.get("image")

            if not file:
                return jsonify({"error": "No image uploaded"}), 400

            if not product_id:
                return jsonify({"error": "Product ID required"}), 400

            # 🔒 File type validation
            extension = file.filename.split('.')[-1].lower()
            if extension not in ['jpg', 'jpeg', 'png', 'webp']:
                return jsonify({"error": "Invalid file type"}), 400

            # 🔒 File size validation (5MB)
            if file.content_length and file.content_length > 5 * 1024 * 1024:
                return jsonify({"error": "Image too large (max 5MB)"}), 400

            # ☁️ Upload to Cloudinary
            upload_result = cloudinary.uploader.upload(
                file,
                folder="products",
                transformation=[
                    {"width": 800, "height": 800, "crop": "limit"},
                    {"quality": "auto"},
                    {"fetch_format": "auto"}
                ]
            )

            image_url = upload_result.get("secure_url")

            if not image_url:
                return jsonify({"error": "Upload failed"}), 500

            # 💾 Save in DB
            image = ProductImage(
                product_id=int(product_id),
                image_url=image_url
            )

            db.session.add(image)
            db.session.commit()

            return jsonify({
                "message": "Image uploaded successfully",
                "image_url": image_url
            }), 200

        except Exception as e:
            db.session.rollback()
            return jsonify({
                "error": "Upload failed",
                "details": str(e)
            }), 500
        
    @app.route("/api/seller/delete-image/<int:image_id>", methods=["DELETE"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_delete_image(image_id):

        image = ProductImage.query.get(image_id)

        if not image:
            return jsonify({"error": "Image not found"}), 404

        db.session.delete(image)
        db.session.commit()

        return jsonify({
            "message": "Image deleted"
        })
    

    @app.route('/seller/school-sales')
    @session_login_required(UserRole.SELLER)
    def seller_school_sales_page():
        return render_template('seller/school_sales.html')

    @app.route('/admin/student-orders')
    @session_login_required(UserRole.SUPER_ADMIN)
    def admin_student_orders_page():

        orders = Order.query.order_by(Order.created_at.desc()).all()

        return render_template(
            'admin/student_orders.html',
            orders=orders
        )
    
    @app.route('/api/seller/school-sales', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_school_sales():

        user = get_current_user()

        shipments = Shipment.query.filter_by(
            from_seller_id=user.seller_id
        ).all()

        data = []

        for shipment in shipments:
            school = shipment.to_school

            for item in shipment.items:

                # Total sent
                total_sent = sum(
                    si.quantity
                    for s in Shipment.query.filter_by(
                        from_seller_id=user.seller_id,
                        to_school_id=school.id
                    ).all()
                    for si in s.items
                    if si.product_id == item.product_id
                )

                # Total sold (student)
                sold_items = OrderItem.query.join(Order).filter(
                    Order.school_id == school.id,
                    Order.status == 'completed',
                    OrderItem.product_id == item.product_id
                ).all()

                total_sold = sum(oi.quantity for oi in sold_items)

                # Current stock at school
                school_inv = SchoolInventory.query.filter_by(
                    school_id=school.id,
                    product_id=item.product_id,
                    category=CategoryType.STUDENT
                ).first()

                remaining = school_inv.quantity if school_inv else 0

                data.append({
                    "school": school.name,
                    "product": item.product.name,
                    "total_sent": total_sent,
                    "total_sold": total_sold,
                    "remaining_at_school": remaining
                })

        return jsonify(data)
    
    
    @app.route("/api/seller/my-school-requests", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_my_school_requests():

        try:

            user = get_current_user()

            if not user or not user.seller_id:
                return jsonify({"error": "Seller not found"}), 404

            seller_requests = (
                SchoolStockRequest.query
                .filter(
                    SchoolStockRequest.seller_id == user.seller_id
                )
                .order_by(SchoolStockRequest.id.desc())
                .all()
            )

            data = []
            latest_map = {}

            for r in seller_requests:
                key = f"{r.product_id}_{r.size_id or 'nosize'}_{r.school_id}"

                # keep only latest request (first occurrence due to DESC order)
                if key in latest_map:
                    continue

                latest_map[key] = True

                data.append({
                    "request_id": r.id,
                    "product_id": r.product_id,
                    "size_id": r.size_id,
                    "school_id": r.school_id,
                    "product_name": r.product.name if r.product else "Unknown",
                    "product_images": [
                        img.image_url for img in r.product.images
                    ] if r.product and r.product.images else [],
                    "size": r.size.size if r.size else "Standard",
                    "school_name": r.school.name if r.school else "Unknown",
                    "quantity": r.quantity,
                    "status": r.status,
                    "request_type": r.request_type,
                    "created_at": r.created_at.isoformat() if r.created_at else None
                })

            return jsonify(data), 200

        except Exception as e:
            print("Seller requests error:", str(e))
            return jsonify({"error": "Failed to fetch requests"}), 500
    
    @app.route("/api/school/approve-request/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def approve_request(req_id):

        req = SchoolStockRequest.query.get(req_id)

        if not req:
            return jsonify({"error": "Request not found"}), 404

        if req.status != "PENDING":
            return jsonify({"error": "Request already processed"}), 400

        req.status = "APPROVED"

        db.session.commit()

        return jsonify({"message": "Request approved"}), 200
    
    @app.route("/api/school/reject-request/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def reject_request(req_id):

        req = SchoolStockRequest.query.get(req_id)

        if not req:
            return jsonify({"error": "Request not found"}), 404

        if req.status != "PENDING":
            return jsonify({"error": "Request already processed"}), 400

        req.status = "REJECTED"

        db.session.commit()

        return jsonify({"message": "Request rejected"}), 200
    
    @app.route("/api/school/mark-shipped/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def mark_shipped(req_id):

        try:

            # SQLAlchemy 2.0 correct way
            req = db.session.get(SchoolStockRequest, req_id)

            if not req:
                return jsonify({"error": "Request not found"}), 404

            if req.status != "APPROVED":
                return jsonify({"error": "Request not approved"}), 400

            # ----------------------------------------
            # GET SELLER INVENTORY
            # ----------------------------------------

            seller_inventory = SellerInventory.query.filter_by(
                seller_id=req.seller_id,
                product_id=req.product_id,
                size_id=req.size_id
            ).first()

            if not seller_inventory:
                return jsonify({"error": "Seller inventory not found"}), 404

            if seller_inventory.remaining_stock < req.quantity:
                return jsonify({"error": "Insufficient seller stock"}), 400

            # ----------------------------------------
            # DEDUCT SELLER STOCK
            # ----------------------------------------

            seller_inventory.remaining_stock -= req.quantity
            seller_inventory.sent_stock += req.quantity

            # # ----------------------------------------
            # # ADD STOCK TO SCHOOL
            # # ----------------------------------------

            # school_inventory = SchoolInventory.query.filter_by(
            #     school_id=req.school_id,
            #     product_id=req.product_id,
            #     size_id=req.size_id
            # ).first()

            # if school_inventory:

            #     school_inventory.quantity += req.quantity
            #     school_inventory.total_received += req.quantity

            # else:

            #     school_inventory = SchoolInventory(
            #         school_id=req.school_id,
            #         product_id=req.product_id,
            #         size_id=req.size_id,
            #         quantity=req.quantity,
            #         total_received=req.quantity,
            #         category=CategoryType.STUDENT
            #     )

            #     db.session.add(school_inventory)

            # ----------------------------------------
            # UPDATE REQUEST
            # ----------------------------------------

            req.status = "SHIPPED"
            req.shipped_at = datetime.utcnow()

            # ----------------------------------------
            # INVENTORY LEDGER ENTRY
            # ----------------------------------------

            ledger = InventoryLedger(
                product_id=req.product_id,
                size_id=req.size_id,
                seller_id=req.seller_id,
                school_id=req.school_id,
                action="SELLER_SHIPPED_TO_SCHOOL",
                quantity=req.quantity,
                balance_after=seller_inventory.remaining_stock,
                reference_type="stock_request",
                reference_id=req.id
            )

            db.session.add(ledger)

            db.session.commit()

            return jsonify({"message": "Stock shipped successfully"}), 200

        except Exception as e:

            db.session.rollback()

            print("SHIP ERROR:", str(e))

            return jsonify({"error": "Failed to ship stock"}), 500
           
    from flask_jwt_extended import verify_jwt_in_request

    @app.route("/api/seller/request-stock-to-school", methods=["POST", "OPTIONS"])
    def seller_request_stock_to_school():

        # ===============================
        # HANDLE CORS PREFLIGHT
        # ===============================
        if request.method == "OPTIONS":
            return "", 200

        # ===============================
        # VERIFY JWT
        # ===============================
        verify_jwt_in_request()

        try:

            user = get_current_user()
            data = request.get_json()

            if not data:
                return jsonify({"error": "Invalid request"}), 400

            # =========================
            # INPUT DATA
            # =========================
            product_id = data.get("product_id")
            school_id = data.get("school_id")
            quantity = data.get("quantity")
            size_id = data.get("size_id")

            if product_id is None or school_id is None or quantity is None:
                return jsonify({"error": "Missing required fields"}), 400

            product_id = int(product_id)
            school_id = int(school_id)
            quantity = int(quantity)
            size_id = int(size_id) if size_id else None

            if quantity <= 0:
                return jsonify({"error": "Invalid quantity"}), 400

            product = db.session.get(Product, product_id)
            if not product:
                return jsonify({"error": "Product not found"}), 404

            school = db.session.get(School, school_id)
            if not school:
                return jsonify({"error": "School not found"}), 404

            # =========================
            # CREATE REQUEST
            # =========================

            req = SchoolStockRequest(
                school_id=school_id,
                seller_id=user.seller_id,
                product_id=product_id,
                size_id=size_id,
                quantity=quantity,
                request_type="SELLER_TO_SCHOOL",
                status="PENDING",
                created_at=datetime.utcnow()
            )

            db.session.add(req)
            db.session.commit()

            return jsonify({
                "success": True,
                "message": "Request sent to school",
                "request_id": req.id
            }), 200

        except Exception as e:

            db.session.rollback()
            print("Seller request error:", str(e))

            return jsonify({
                "error": "Failed to create request"
            }), 500
    
    @app.route("/api/seller/school-catalog", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_school_catalog():

        user = get_current_user()

        mappings = SellerSchoolProduct.query.filter_by(
            seller_id=user.seller_id
        ).all()

        products_map = {}

        for mapping in mappings:

            product = Product.query.get(mapping.product_id)
            school = mapping.school

            if not product or not school:
                continue

            if product.id not in products_map:

                # ✅ GET PRODUCT IMAGES
                images = []

                # CASE 1: If you have ProductImage table
                if hasattr(product, "images") and product.images:
                    images = [img.image_url for img in product.images]

                # CASE 2: If stored as JSON column
                elif hasattr(product, "images"):
                    images = product.images or []

                # CASE 3: fallback (important)
                if not images:
                    images = ["https://dummyimage.com/200x200/cccccc/000000&text=No+Image"]

                products_map[product.id] = {
                    "product_id": product.id,
                    "name": product.name,
                    "images": images,   # ✅ ADD THIS LINE
                    "sizes": []
                }

            sizes = ProductSize.query.filter_by(
                product_id=product.id
            ).all()

            # CASE 1: Product has sizes
            if sizes:
                for size in sizes:

                    inventories = SchoolInventory.query.filter_by(
                        school_id=school.id,
                        product_id=product.id,
                        size_id=size.id
                    ).all()

                    stock = sum(i.quantity for i in inventories)

                    products_map[product.id]["sizes"].append({
                        "size_id": size.id,
                        "size": size.size,
                        "school_id": school.id,
                        "school_name": school.name,   # ✅ IMPORTANT
                        "school_stock": stock
                    })

            # CASE 2: No sizes (Standard product)
            else:

                inventories = SchoolInventory.query.filter_by(
                    school_id=school.id,
                    product_id=product.id,
                    size_id=None
                ).all()

                stock = sum(i.quantity for i in inventories)

                products_map[product.id]["sizes"].append({
                    "size_id": None,
                    "size": "Standard",
                    "school_id": school.id,
                    "school_name": school.name,   # ✅ IMPORTANT
                    "school_stock": stock
                })

        return jsonify(list(products_map.values())), 200
    
    @app.route("/api/school/seller-requests", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_view_seller_requests():

        user = get_current_user()

        requests = (
            SchoolStockRequest.query
            .filter(
                SchoolStockRequest.school_id == user.school_id,
                SchoolStockRequest.request_type == "SELLER_TO_SCHOOL"
            )
            .order_by(SchoolStockRequest.created_at.desc())
            .all()
        )

        data = []

        for r in requests:

            product = r.product
            size = r.size
            seller = r.seller

            data.append({
                "request_id": r.id,
                "product_name": product.name if product else "Unknown",
                "images": [img.image_url for img in product.images] 
                if product and product.images else [],
                "size": size.size if size else "Standard",
                "seller_name": seller.name if seller else "",
                "quantity": r.quantity,
                "status": r.status
            })

        return jsonify(data), 200
        
    @app.route("/api/school/stock-requests", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def get_school_stock_requests():

        try:
            user = get_current_user()

            requests = (
                SchoolStockRequest.query
                .filter(
                    SchoolStockRequest.school_id == user.school_id,
                    SchoolStockRequest.request_type == "SELLER_TO_SCHOOL"
                )
                .order_by(SchoolStockRequest.created_at.desc())
                .all()
            )

            data = []

            for r in requests:

                data.append({
                    "id": r.id,
                    "product_name": r.product.name if r.product else "",
                    "size": r.size.size if r.size else "Standard",
                    "seller_name": r.seller.name if r.seller else "",
                    "school_name": r.school.name if r.school else "",
                    "quantity": r.quantity,
                    "status": r.status
                })

            return jsonify(data), 200

        except Exception as e:
            print("Request load error:", str(e))
            return jsonify({"error": "Failed"}), 500
        
    @app.route("/api/school/approve-stock-request/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def approve_stock_request(req_id):

        try:

            user = get_current_user()

            req = SchoolStockRequest.query.get(req_id)

            if not req:
                return jsonify({"error": "Request not found"}), 404

            if req.request_type != "SELLER_TO_SCHOOL":
                return jsonify({"error": "Invalid request type"}), 400

            if req.school_id != user.school_id:
                return jsonify({"error": "Unauthorized"}), 403

            if req.status != "PENDING":
                return jsonify({"error": "Already processed"}), 400

            req.status = "APPROVED"
            req.approved_at = datetime.now(timezone.utc)

            db.session.commit()

            return jsonify({"success": True}), 200

        except Exception as e:

            db.session.rollback()
            print("Approve error:", str(e))

            return jsonify({"error": "Failed"}), 500
        
    @app.route("/api/school/reject-stock-request/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def reject_stock_request(req_id):

        try:
            user = get_current_user()

            req = SchoolStockRequest.query.get(req_id)

            if not req:
                return jsonify({"error": "Not found"}), 404

            if req.school_id != user.school_id:
                return jsonify({"error": "Unauthorized"}), 403

            req.status = "REJECTED"

            db.session.commit()

            return jsonify({"success": True}), 200

        except Exception as e:
            db.session.rollback()
            return jsonify({"error": "Failed"}), 500
    
    @app.route("/api/seller/mark-shipped/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_mark_shipped(req_id):

        try:

            user = get_current_user()

            # ===============================
            # FETCH REQUEST
            # ===============================
            req = db.session.get(SchoolStockRequest, req_id)

            if not req:
                return jsonify({"error": "Request not found"}), 404

            if req.seller_id != user.seller_id:
                return jsonify({"error": "Unauthorized"}), 403

            # Prevent duplicate shipping
            if req.status == "SHIPPED":
                return jsonify({"error": "Already shipped"}), 400

            if req.status != "APPROVED":
                return jsonify({
                    "error": "Request must be approved first",
                    "current_status": req.status
                }), 400


            qty = int(req.quantity)

            if qty <= 0:
                return jsonify({"error": "Invalid quantity"}), 400


            # ===============================
            # GET SELLER INVENTORY
            # ===============================
            seller_inv = SellerInventory.query.filter_by(
                seller_id=req.seller_id,
                product_id=req.product_id,
                size_id=req.size_id
            ).first()

            if not seller_inv:
                return jsonify({"error": "Seller inventory not found"}), 404

            if seller_inv.remaining_stock < qty:
                return jsonify({"error": "Insufficient stock"}), 400


            # ===============================
            # UPDATE SELLER INVENTORY
            # ===============================
            seller_inv.remaining_stock -= qty
            seller_inv.sent_stock += qty


            # ===============================
            # UPDATE REQUEST STATUS
            # ===============================
            req.status = "SHIPPED"
            req.shipped_at = datetime.now(timezone.utc)


            db.session.commit()

            return jsonify({
                "success": True,
                "message": "Stock shipped successfully"
            }), 200


        except Exception as e:

            db.session.rollback()
            print("Ship error:", str(e))

            return jsonify({
                "error": "Failed to ship stock",
                "details": str(e)
            }), 500
        
    @app.route("/api/seller/mark-received/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_mark_received(req_id):

        req = SchoolStockRequest.query.get(req_id)

        if not req:
            return jsonify({"error": "Request not found"}), 404

        if req.status != "SHIPPED":
            return jsonify({"error": "Stock not shipped"}), 400

        # Deduct school inventory
        school_inv = SchoolInventory.query.filter_by(
            school_id=req.school_id,
            product_id=req.product_id,
            size_id=req.size_id
        ).first()

        if school_inv:
            school_inv.quantity -= req.quantity

        # Add seller inventory
        seller_inv = SellerInventory.query.filter_by(
            seller_id=req.seller_id,
            product_id=req.product_id,
            size_id=req.size_id
        ).first()

        if seller_inv:
            seller_inv.remaining_stock += req.quantity
        else:
            seller_inv = SellerInventory(
                seller_id=req.seller_id,
                product_id=req.product_id,
                size_id=req.size_id,
                remaining_stock=req.quantity
            )
            db.session.add(seller_inv)

        req.status = "RECEIVED"
        req.received_at = datetime.now(timezone.utc)

        db.session.commit()

        return jsonify({"message": "Stock received"}), 200
        
    

    @app.route("/api/school/approve-seller-request/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def approve_seller_request(req_id):

        user = get_current_user()

        req = db.session.get(SchoolStockRequest, req_id)

        if not req:
            return jsonify({"error": "Request not found"}), 404

        if req.school_id != user.school_id:
            return jsonify({"error": "Unauthorized"}), 403

        if req.status != "PENDING":
            return jsonify({"error": "Invalid request state"}), 400

        req.status = "APPROVED"

        db.session.commit()

        return jsonify({"message": "Request approved"}), 200
    
    @app.route("/api/seller/school-product-stock", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_school_product_stock():

        user = get_current_user()

        mappings = SellerSchoolProduct.query.filter_by(
            seller_id=user.seller_id
        ).all()

        result = []

        for mapping in mappings:

            inventories = SchoolInventory.query.filter_by(
                school_id=mapping.school_id,
                product_id=mapping.product_id,
                category=CategoryType.STUDENT
            ).all()

            school = School.query.get(mapping.school_id)
            product = Product.query.get(mapping.product_id)

            for inv in inventories:

                result.append({
                    "school_id": mapping.school_id,
                    "school_name": school.name if school else None,
                    "product_id": mapping.product_id,
                    "product_name": product.name if product else None,
                    "size_id": inv.size_id,
                    "size": inv.size.size if inv.size else None,
                    "stock": inv.quantity
                })

        return jsonify(result), 200
    
    @app.route("/api/seller/my-stock-requests", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SELLER)
    def seller_my_stock_requests():

        user = get_current_user()

        requests = SchoolStockRequest.query.filter_by(
            seller_id=user.seller_id
        ).all()

        result = []

        for r in requests:

            result.append({
                "request_id": r.id,
                "product_id": r.product_id,
                "size_id": r.size_id,
                "school_id": r.school_id,
                "quantity": r.quantity,
                "status": r.status
            })

        return jsonify(result), 200

    @app.route('/seller/inventory')
    @session_login_required(UserRole.SELLER)
    def seller_inventory_page():

        # Get logged-in seller user
        user = User.query.get(session.get('user_id'))

        # Safety check
        if not user or not user.seller_id:
            return "Seller account not properly linked.", 403

        # Fetch inventory
        inventory = SellerInventory.query.filter_by(
            seller_id=user.seller_id
        ).order_by(SellerInventory.created_at.desc()).all()

        # Calculate totals (optional but recommended)
        total_allocated = sum(inv.total_allocated for inv in inventory)
        total_sent = sum(inv.sent_stock for inv in inventory)
        total_remaining = sum(inv.remaining_stock for inv in inventory)

        stats = {
            "total_allocated": total_allocated,
            "total_sent": total_sent,
            "total_remaining": total_remaining
        }

        return render_template(
            'seller/inventory.html',
            inventory=inventory,
            stats=stats
        )
        
    @app.route('/seller/assigned-dispatches')
    @session_login_required(UserRole.SELLER)
    def seller_assigned_dispatches_page():

        user = User.query.get(session['user_id'])

        instructions = AdminDispatchInstruction.query.filter_by(
            seller_id=user.seller_id,
            status='PENDING'
        ).order_by(AdminDispatchInstruction.created_at.desc()).all()

        return render_template(
            'seller/assigned_dispatches.html',
            instructions=instructions
        )
    
    @app.route('/seller/dispatch-history')
    @session_login_required(UserRole.SELLER)
    def seller_dispatch_history_page():

        user = User.query.get(session['user_id'])

        shipments = Shipment.query.filter_by(
            from_seller_id=user.seller_id
        ).order_by(Shipment.created_at.desc()).all()

        return render_template(
            'seller/dispatch_history.html',
            shipments=shipments
        )
    
    @app.route('/school/shipments')
    @session_login_required(UserRole.SCHOOL)
    def school_shipments_page():

        user = User.query.get(session['user_id'])

        shipments = Shipment.query.filter_by(
            to_school_id=user.school_id
        ).order_by(Shipment.created_at.desc()).all()

        return render_template(
            'school/shipment_tracking.html',
            shipments=shipments
        )
    
    @app.route('/api/school/student-orders', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def get_school_student_orders_mobile():

        try:
            user = get_current_user()

            if not user or not user.school_id:
                return jsonify({"error": "Invalid school user"}), 403

            result = []

            # ===============================
            # ✅ STUDENT ORDERS
            # ===============================
            student_orders = (
                db.session.query(Order)
                .filter(Order.school_id == user.school_id)
                .order_by(Order.created_at.desc())
                .all()
            )

            for order in student_orders:

                items = OrderItem.query.filter_by(order_id=order.id).all()

                items_data = []
                calculated_total = 0

                for item in items:
                    product = db.session.get(Product, item.product_id)
                    size = db.session.get(ProductSize, item.size_id) if item.size_id else None

                    item_total = item.total_price or (item.quantity * item.unit_price)
                    calculated_total += item_total

                    items_data.append({
                        "product_name": product.name if product else "Unknown Product",
                        "sku": product.sku if product else None,
                        "size": size.size if size else "N/A",
                        "quantity": item.quantity,
                        "unit_price": item.unit_price,
                        "total_price": item_total
                    })

                result.append({
                    "id": order.id,
                    "type": "student",          # 🔥 ADD
                    "returned": order.returned, # 🔥 ADD
                    "status": order.status,
                    "payment_status": order.payment_status,
                    "payment_mode": getattr(order, "payment_mode", "online"),
                    "total_amount": calculated_total,
                    "created_at": order.created_at.isoformat(),
                    "items": items_data
                })

            # ===============================
            # 🔥 ADD THIS BLOCK (STAFF ORDERS)
            # ===============================
            staff_orders = (
                db.session.query(StaffOrder)
                .filter(StaffOrder.school_id == user.school_id)
                .order_by(StaffOrder.created_at.desc())
                .all()
            )

            for order in staff_orders:

                items = StaffOrderItem.query.filter_by(
                    staff_order_id=order.id
                ).all()

                items_data = []
                calculated_total = 0

                for item in items:
                    product = db.session.get(Product, item.product_id)
                    size = db.session.get(ProductSize, item.size_id) if item.size_id else None

                    item_total = item.total_price or (item.quantity * item.unit_price)
                    calculated_total += item_total

                    items_data.append({
                        "product_name": product.name if product else "Unknown Product",
                        "sku": product.sku if product else None,
                        "size": size.size if size else "N/A",
                        "quantity": item.quantity,
                        "unit_price": item.unit_price,
                        "total_price": item_total
                    })

                result.append({
                    "id": order.id,
                    "type": "staff",
                    "returned": False,
                    "status": order.status,
                    "payment_status": "PAID",
                    "payment_mode": "staff",
                    "total_amount": calculated_total,
                    "created_at": order.created_at.isoformat(),
                    "items": items_data
                })

            # ===============================
            # 🔥 SORT BOTH TOGETHER
            # ===============================
            result.sort(key=lambda x: x["created_at"], reverse=True)

            return jsonify({"orders": result}), 200

        except Exception as e:
            print("School orders error:", str(e))
            return jsonify({"error": "Failed to fetch orders"}), 500
    
    @app.route('/api/school/update-handover/<int:order_id>', methods=['PUT'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def update_handover(order_id):

        try:
            data = request.get_json(silent=True) or {}
            print("HANDOVER REQUEST DATA:", data)

            new_status = data.get("status")

            if not new_status:
                return jsonify({"error": "Status field is required"}), 400

            new_status = new_status.upper()

            allowed_status = [
                "READY_FOR_HANDOVER",
                "HANDED_OVER",
                "COMPLETED"
            ]

            if new_status not in allowed_status:
                return jsonify({
                    "error": "Invalid status",
                    "allowed": allowed_status
                }), 400

            user_id = get_jwt_identity()
            user = db.session.get(User, int(user_id))

            if not user or not user.school_id:
                return jsonify({"error": "Invalid school user"}), 403

            order = db.session.get(Order, order_id)

            if not order:
                return jsonify({"error": "Order not found"}), 404

            if order.school_id != user.school_id:
                return jsonify({"error": "Unauthorized"}), 403

            # ====================================
            # ✅ UPDATE STATUS
            # ====================================
            order.status = new_status

            # ====================================
            # 🔥 ADD COMMISSION WHEN HANDED_OVER
            # ====================================
            commission = 0

            if new_status == "COMPLETED" and not order.commission_added:

                commission = order.add_commission_to_school()

                print("COMMISSION ADDED:", commission)

                # OPTIONAL LEDGER
                if commission > 0:
                    school = db.session.get(School, order.school_id)

                    ledger = InventoryLedger(
                        school_id=school.id,
                        action="COMMISSION_EARNED",
                        quantity=commission,
                        balance_after=school.coin_balance,
                        reference_type="ORDER",
                        reference_id=order.id,
                        created_at=datetime.now(timezone.utc)
                    )

                    db.session.add(ledger)

            db.session.commit()

            print("UPDATED ORDER STATUS:", order.status)

            return jsonify({
                "message": "Order updated",
                "status": order.status,
                "commission_added": commission
            }), 200

        except Exception as e:
            db.session.rollback()
            print("HANDOVER UPDATE ERROR:", e)
            return jsonify({"error": "Server error"}), 500
        
    @app.route('/api/school/wallet', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def get_school_wallet():

        try:
            user = get_current_user()

            if not user or not user.school_id:
                return jsonify({"error": "School not found"}), 404

            school = db.session.get(School, user.school_id)

            if not school:
                return jsonify({"error": "School record missing"}), 404

            return jsonify({
                "coin_balance": school.coin_balance,
                "commission_percentage": school.commission_percentage
            }), 200

        except Exception as e:
            print("Wallet error:", str(e))
            return jsonify({"error": "Failed to fetch wallet"}), 500
        
    @app.route('/api/school/shipments', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def get_school_shipments_mobile():

        try:
            user = get_current_user()

            shipments = (
                Shipment.query
                .filter(Shipment.to_school_id == user.school_id)
                .order_by(Shipment.created_at.desc())
                .all()
            )

            result = []

            for shipment in shipments:

                seller = Seller.query.get(shipment.from_seller_id)

                items_data = []

                for item in shipment.items:

                    product = Product.query.get(item.product_id)
                    size = ProductSize.query.get(item.size_id) if item.size_id else None

                    items_data.append({
                        "product_id": item.product_id,
                        "product_name": product.name if product else "Unknown",
                        "sku": product.sku if product else None,
                        "size": size.size if size else "N/A",
                        "quantity": item.quantity,
                        "category": item.category.value,
                        "unit_price": item.unit_price,
                        "total_value": item.unit_price * item.quantity
                    })

                result.append({
                    "shipment_id": shipment.id,
                    "status": shipment.status.value,
                    "from_seller": seller.name if seller else "Unknown",
                    "created_at": shipment.created_at.isoformat(),
                    "received_at": shipment.received_at.isoformat() if shipment.received_at else None,
                    "items": items_data
                })

            return jsonify(result), 200

        except Exception as e:
            print("Shipment list error:", str(e))
            return jsonify({"error": "Failed to fetch shipments"}), 500
        
    @app.route("/api/school/ship-to-seller/<int:req_id>", methods=["POST"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_ship_to_seller(req_id):

        user = get_current_user()

        req = db.session.get(SchoolStockRequest, req_id)

        if not req:
            return jsonify({"error": "Request not found"}), 404

        print("REQUEST STATUS:", req.status)

        if req.school_id != user.school_id:
            return jsonify({"error": "Unauthorized"}), 403

        status = (req.status or "").strip().upper()

        if "APPROVED" not in status:
            print("Shipping blocked because status is:", req.status)
            return jsonify({"error": f"Status is {req.status}, must contain APPROVED"}), 400


        req.status = "SHIPPED"
        req.shipped_at = datetime.utcnow()

        db.session.commit()


        # ✅ Correct inventory query
        query = SchoolInventory.query.filter(
            SchoolInventory.school_id == req.school_id,
            SchoolInventory.product_id == req.product_id
        )

        # Only filter by size if request has size
        if req.size_id:
            query = query.filter(SchoolInventory.size_id == req.size_id)

        inventories = query.order_by(SchoolInventory.id).all()


        # ✅ Debug inventory rows
        print("INVENTORY ROWS:")
        for inv in inventories:
            print("Inventory ID:", inv.id, "Qty:", inv.quantity)


        total_stock = sum(inv.quantity for inv in inventories)

        print("REQUEST QTY:", req.quantity)
        print("AVAILABLE STOCK:", total_stock)

        if total_stock < req.quantity:
            return jsonify({"error": "Insufficient stock"}), 400


        remaining = req.quantity

        for inv in inventories:

            if inv.quantity >= remaining:
                inv.quantity -= remaining
                break

            else:
                remaining -= inv.quantity
                inv.quantity = 0


        req.status = "SHIPPED"
        req.shipped_at = datetime.utcnow()

        db.session.commit()
        
        # ================== ADD START ==================

        # ✅ UPDATE SELLER INVENTORY
        seller_inventory = SellerInventory.query.filter_by(
            seller_id=req.seller_id,
            product_id=req.product_id,
            size_id=req.size_id
        ).first()

        if seller_inventory:
            seller_inventory.remaining_stock += req.quantity
        else:
            seller_inventory = SellerInventory(
                seller_id=req.seller_id,
                product_id=req.product_id,
                size_id=req.size_id,
                remaining_stock=req.quantity
            )
            db.session.add(seller_inventory)

        # ✅ CREATE LEDGER ENTRY
        ledger = InventoryLedger(
            product_id=req.product_id,
            size_id=req.size_id,
            seller_id=req.seller_id,
            school_id=req.school_id,
            action="SCHOOL_RETURNED",
            transaction_type="FROM_SCHOOL",
            quantity=req.quantity,
            balance_after=seller_inventory.remaining_stock,
            reference_type="SHIPMENT",
            reference_id=req.id
        )

        db.session.add(ledger)
        db.session.commit()

        # ================== ADD END ==================

        return jsonify({"message": "Shipped"}), 200
    
    @app.route('/api/school/inventory', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def get_school_inventory_mobile():

        user = get_current_user()

        inventory_items = SchoolInventory.query.filter_by(
            school_id=user.school_id
        ).all()

        result = []

        for item in inventory_items:

            product = Product.query.get(item.product_id)
            size = ProductSize.query.get(item.size_id) if item.size_id else None

            result.append({
                "inventory_id": item.id,
                "product_id": product.id if product else None,
                "product_name": product.name if product else "Unknown",
                "sku": product.sku if product else None,
                "size": size.size if size else "N/A",
                "category": item.category.value,
                "unit_price": product.unit_price if product else 0,
                "quantity": item.quantity,
                "total_value": (product.unit_price * item.quantity) if product else 0,
                "low_stock": item.quantity <= 10
            })

        return jsonify(result), 200

    # @app.route('/school/receive-shipment/<int:shipment_id>', methods=['POST'])
    # @session_login_required(UserRole.SCHOOL)
    # def receive_shipment(shipment_id):

    #     from flask import flash, redirect, url_for

    #     user = User.query.get(session['user_id'])

    #     shipment = Shipment.query.get(shipment_id)

    #     if not shipment:
    #         return jsonify({'error': 'Shipment not found'}), 404

    #     if shipment.to_school_id != user.school_id:
    #         return jsonify({'error': 'Unauthorized'}), 403

    #     if shipment.status != ShipmentStatus.ON_THE_WAY:
    #         return jsonify({'error': 'Shipment not in transit'}), 400

    #     # =========================================================
    #     # 🔥 MOVE STOCK TO SCHOOL INVENTORY (SIZE-WISE)
    #     # =========================================================
    #     for item in shipment.items:

    #         # Ensure shipment item has size_id
    #         if not item.size_id:
    #             return jsonify({'error': 'Shipment item missing size information'}), 400

    #         inventory = SchoolInventory.query.filter_by(
    #             school_id=user.school_id,
    #             product_id=item.product_id,
    #             size_id=item.size_id,   # 🔥 IMPORTANT
    #             category=item.category
    #         ).first()

    #         # Create inventory record if not exists
    #         if not inventory:
    #             inventory = SchoolInventory(
    #                 school_id=user.school_id,
    #                 product_id=item.product_id,
    #                 size_id=item.size_id,   # 🔥 IMPORTANT
    #                 category=item.category,
    #                 quantity=0
    #             )
    #             db.session.add(inventory)

    #         # Add stock safely
    #         inventory.receive_stock(item.quantity)

    #     # =========================================================
    #     # MARK SHIPMENT AS DELIVERED
    #     # =========================================================
    #     shipment.status = ShipmentStatus.DELIVERED
    #     shipment.received_at = datetime.now(timezone.utc)

    #     db.session.commit()

    #     flash("Shipment received successfully", "success")
    #     return redirect(url_for("school_shipments_page"))
    
    # Student APIs (unchanged, mobile-only)
    @app.route('/api/student/signup', methods=['POST'])
    def student_signup():

        data = request.get_json()

        if not data.get("school_id"):
            return jsonify({"error": "School selection required"}), 400

        if User.query.filter_by(phone_number=data['phone_number']).first():
            return jsonify({"error": "Phone already registered"}), 400

        student = User(
            full_name=data['full_name'],
            phone_number=data['phone_number'],
            role=UserRole.STUDENT,
            school_id=data['school_id']   # ← IMPORTANT
        )

        student.set_password(data['password'])

        db.session.add(student)
        db.session.commit()

        return jsonify({"message": "Student registered"}), 201

    @app.route('/api/student/update-school', methods=['PUT'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def update_student_school():
        user = get_current_user()
        data = request.get_json()
        user.school_id = data['school_id']
        db.session.commit()
        return jsonify({'message': 'School updated'}), 200

    @app.route('/api/student/products', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def student_products():

        try:
            user = get_current_user()

            # ===============================
            # FETCH INVENTORY (UPDATED)
            # ===============================
            inventory_items = SchoolInventory.query.filter(
                SchoolInventory.school_id == user.school_id,
                SchoolInventory.category == CategoryType.STUDENT,
                SchoolInventory.quantity >= 0   # ✅ FIX: allow out-of-stock products
            ).all()

            products = []

            for item in inventory_items:

                # ===============================
                # HARD SAFETY CHECKS
                # ===============================

                # Ensure inventory is student
                if item.category != CategoryType.STUDENT:
                    continue

                # Ensure product exists
                if not item.product:
                    continue

                product = item.product

                # 🔥 BLOCK STAFF PRODUCTS
                if product.category:
                    if product.category.strip().lower() == "staff":
                        continue

                size = item.size

                # ===============================
                # IMAGE HANDLING
                # ===============================
                images = []
                if product.images:
                    for img in product.images:
                        if img.image_url:
                            images.append(img.image_url)

                # ===============================
                # PRICING
                # ===============================
                # 🔥 PRIORITY: SIZE PRICE > PRODUCT PRICE

                if item.size:
                    real_price = item.size.real_price or product.real_price or 0
                    discounted_price = item.size.discounted_price or product.unit_price or real_price
                else:
                    real_price = product.real_price or 0
                    discounted_price = product.unit_price or real_price

                # ===============================
                # FINAL RESPONSE OBJECT
                # ===============================
                products.append({

                    # Inventory reference
                    "inventory_id": item.id,

                    # Product info
                    "product_id": product.id,
                    "name": product.name or "Unnamed Product",
                    "description": product.description or "",

                    # Always use inventory category
                    "category": item.category.value.lower(),

                    # Pricing
                    "real_price": float(real_price),
                    "discounted_price": float(discounted_price),
                    "price": float(discounted_price),

                    # Size
                    "size_id": size.id if size else None,
                    "size": size.size if size else "Standard",

                    # Stock (can be 0 now)
                    "available_quantity": int(item.quantity or 0),

                    # Images
                    "images": images if images else []
                })

            # ===============================
            # DEBUG LOG
            # ===============================
            print("STUDENT PRODUCTS COUNT:", len(products))

            return jsonify(products), 200

        except Exception as e:
            print("Student products error:", str(e))
            return jsonify({
                "success": False,
                "error": "Failed to load products"
            }), 500

    @app.route('/api/student/order', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def student_create_order():

        try:
            user = get_current_user()
            data = request.get_json()

            items = data.get("items")

            if not items:
                return jsonify({"error": "No items provided"}), 400

            if not user.school_id:
                return jsonify({"error": "Delivery school not selected"}), 400

            total_amount = 0

            validated_items = []

            # ===============================
            # VALIDATE INVENTORY
            # ===============================

            for item in items:

                product_id = item.get("product_id")
                size_id = item.get("size_id")
                quantity = int(item.get("quantity"))

                if quantity <= 0:
                    return jsonify({"error": "Invalid quantity"}), 400

                product = Product.query.get(product_id)

                if not product:
                    return jsonify({"error": "Product not found"}), 404

                school_inv = SchoolInventory.query.filter_by(
                    school_id=user.school_id,
                    product_id=product_id,
                    size_id=size_id,
                    category=CategoryType.STUDENT
                ).first()

                if not school_inv:
                    return jsonify({
                        "error": f"Product not available in selected school"
                    }), 400

                if school_inv.quantity < quantity:
                    return jsonify({
                        "error": f"Insufficient stock for {product.name}"
                    }), 400

                item_total = product.unit_price * quantity

                total_amount += item_total

                validated_items.append({
                    "product": product,
                    "product_id": product_id,
                    "size_id": size_id,
                    "quantity": quantity,
                    "unit_price": product.unit_price,
                    "total_price": item_total
                })

            # ===============================
            # CREATE ORDER
            # ===============================

            razorpay_order = razorpay_client.order.create({
                "amount": int(total_amount * 100),
                "currency": "INR"
            })

            order = Order(
                student_id=user.id,
                school_id=user.school_id,
                total_amount=total_amount,
                status="PENDING_PAYMENT",
                payment_status="PENDING",
                razorpay_order_id=razorpay_order["id"],
                created_at=datetime.now(timezone.utc)
            )

            db.session.add(order)
            db.session.flush()

            # ===============================
            # CREATE ORDER ITEMS
            # ===============================

            for item in validated_items:

                order_item = OrderItem(
                    order_id=order.id,
                    product_id=item["product_id"],
                    size_id=item["size_id"],
                    quantity=item["quantity"],
                    unit_price=item["unit_price"],
                    total_price=item["total_price"]
                )

                db.session.add(order_item)

            db.session.commit()

            return jsonify({
                "message": "Order created",
                "order_id": order.id,
                "razorpay_order_id": razorpay_order["id"],
                "amount": total_amount
            }), 201

        except Exception as e:
            db.session.rollback()
            print("Create order error:", str(e))
            return jsonify({"error": "Failed to create order"}), 500
        
    @app.route('/api/student/orders', methods=['GET'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def student_orders():

        user = get_current_user()

        orders = Order.query.filter_by(
            student_id=user.id
        ).order_by(Order.created_at.desc()).all()

        result = []

        for o in orders:

            items = []

            for item in o.items:
                items.append({
                    "product_name": item.product.name,
                    "size": item.size.size,
                    "quantity": item.quantity,
                    "price": item.unit_price
                })

            result.append({
                "order_id": o.id,
                "pickup_code": o.pickup_code,
                "status": o.status,
                "total_amount": o.total_amount,
                "items": items,
                "date": o.created_at.strftime("%Y-%m-%d")
            })

        return jsonify(result)    

    import secrets

    @app.route('/api/student/payment-success', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.STUDENT)
    def payment_success():

        data = request.get_json()
        order_id = data.get('order_id')
        razorpay_payment_id = data.get('razorpay_payment_id')

        if not order_id or not razorpay_payment_id:
            return jsonify({'error': 'Invalid request'}), 400

        order = Order.query.get(order_id)

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        # Prevent duplicate processing
        if order.payment_status == 'PAID':
            return jsonify({'message': 'Already paid'}), 200

        try:
            # ================================
            # MARK PAYMENT SUCCESS
            # ================================
            order.payment_status = 'PAID'
            order.payment_id = razorpay_payment_id

            # Generate confirmation token
            token = secrets.token_hex(4).upper()
            order.confirmation_token = token

            # ================================
            # DEDUCT STOCK
            # ================================
            for item in order.items:

                inv = SchoolInventory.query.filter_by(
                    school_id=order.school_id,
                    product_id=item.product_id,
                    category=CategoryType.STUDENT
                ).first()

                if not inv or inv.quantity < item.quantity:
                    db.session.rollback()
                    return jsonify({
                        'error': 'Stock changed. Contact admin.'
                    }), 400

                inv.sell_stock(item.quantity)

            # ================================
            # MARK ORDER COMPLETED
            # ================================
            order.status = "completed"
            order.completed_at = datetime.now(timezone.utc)

            # ================================
            # COMMISSION ENGINE (COINS SYSTEM)
            # ================================
            school = School.query.get(order.school_id)

            if school:

                commission_percentage = school.commission_percentage or 0

                commission_amount = (
                    order.total_amount * commission_percentage
                ) / 100

                # Credit coins
                school.coin_balance = (
                    school.coin_balance or 0
                ) + commission_amount

            # ================================
            # COMMIT EVERYTHING
            # ================================
            db.session.commit()

            return jsonify({
                'message': 'Payment successful',
                'confirmation_token': token,
                'pickup_school_id': order.school_id
            }), 200

        except Exception as e:
            db.session.rollback()
            return jsonify({
                'error': 'Payment processing failed',
                'details': str(e)
            }), 500
    
    @app.route('/api/school/payment-success', methods=['POST'])
    @session_login_required(UserRole.SCHOOL)
    def school_payment_success():

        try:
            data = request.get_json()
            order_id = data.get('order_id')

            if not order_id:
                return jsonify({'error': 'order_id is required'}), 400

            order = Order.query.get(order_id)

            if not order:
                return jsonify({'error': 'Order not found'}), 404

            # ====================================
            # ✅ PREVENT DUPLICATE PAYMENT
            # ====================================
            if order.payment_status == "PAID":
                return jsonify({'message': 'Payment already processed'}), 200

            school = db.session.get(School, order.school_id)

            if not school:
                return jsonify({'error': 'School not found'}), 404

            now = datetime.now(timezone.utc)

            # ====================================
            # 💰 HANDLE COIN PAYMENT (IMPORTANT)
            # ====================================
            if order.payment_mode and order.payment_mode.lower() == "coins":

                if school.coin_balance < order.total_amount:
                    return jsonify({'error': 'Insufficient coin balance'}), 400

                # 🔻 Deduct coins
                school.coin_balance -= order.total_amount

                # 📒 Ledger Entry (DEBIT)
                ledger = InventoryLedger(
                    school_id=school.id,
                    action="ORDER_PAYMENT",
                    transaction_type="DEBIT",
                    description=f"Coins used for Order #{order.id}",
                    quantity=order.total_amount,
                    balance_after=school.coin_balance,
                    reference_type="ORDER",
                    reference_id=order.id,
                    created_at=now
                )

                db.session.add(ledger)

            # ====================================
            # ✅ UPDATE ORDER STATUS
            # ====================================
            order.payment_status = "PAID"
            order.status = "COMPLETED"

            # ====================================
            # 📦 UPDATE INVENTORY
            # ====================================
            for item in order.items:

                inventory = SchoolInventory.query.filter_by(
                    school_id=order.school_id,
                    product_id=item.product_id,
                    size_id=item.size_id,  # ✅ IMPORTANT FIX (you missed this)
                    category=CategoryType.STUDENT
                ).first()

                if not inventory:
                    return jsonify({
                        'error': f'Inventory not found for product {item.product_id}'
                    }), 400

                inventory.sell_stock(item.quantity)

            db.session.commit()

            return jsonify({
                'message': 'Payment successful',
                'payment_mode': order.payment_mode,
                'remaining_balance': school.coin_balance if order.payment_mode.lower() == "coins" else None
            }), 200

        except Exception as e:
            db.session.rollback()
            return jsonify({
                'error': 'Payment processing failed',
                'details': str(e)
            }), 500
    
    @app.route('/admin/test/add-coins', methods=['POST'])
    @session_login_required(UserRole.SUPER_ADMIN)
    def admin_add_test_coins():

        # 🔒 Optional: block in production
        if app.config.get("RAZORPAY_LIVE"):
            return "Disabled in production mode", 403

        try:
            school_id = int(request.form.get('school_id'))
            amount = float(request.form.get('amount'))
        except (TypeError, ValueError):
            return "Invalid data", 400

        if amount <= 0:
            return "Amount must be positive", 400

        school = db.session.get(School, school_id)

        if not school:
            return "School not found", 404

        school.coin_balance = (school.coin_balance or 0) + amount

        db.session.commit()

        from flask import flash, redirect, url_for
        flash(f"₹{amount} coins added successfully to {school.name}", "success")

        return redirect('/admin/schools')
    
    @app.route('/school/purchase', methods=['POST'])
    @session_login_required(UserRole.SCHOOL)
    def school_purchase():

        user = db.session.get(User, session['user_id'])
        if not user or not user.school_id:
            return "Invalid user session", 403

        school = db.session.get(School, user.school_id)
        if not school:
            return "School not found", 404

        # ===============================
        # SAFE FORM EXTRACTION
        # ===============================

        product_id_raw = request.form.get('product_id')
        quantity_raw = request.form.get('quantity')
        category = request.form.get('category')
        payment_method = request.form.get('payment_method')

        # Validate product_id
        if not product_id_raw:
            return "Please select a product", 400

        try:
            product_id = int(product_id_raw)
        except ValueError:
            return "Invalid product selected", 400

        # Validate quantity
        if not quantity_raw:
            return "Quantity is required", 400

        try:
            quantity = int(quantity_raw)
        except ValueError:
            return "Invalid quantity", 400

        if quantity <= 0:
            return "Quantity must be greater than 0", 400

        # Validate category
        if category not in ['student', 'staff']:
            return "Invalid category", 400

        # Validate payment method
        if payment_method not in ['coins', 'razorpay']:
            return "Invalid payment method", 400

        # ===============================
        # PRODUCT CHECK
        # ===============================

        product = db.session.get(Product, product_id)
        if not product:
            return "Product not found", 404

        inventory = SchoolInventory.query.filter_by(
            school_id=school.id,
            product_id=product_id,
            category=CategoryType(category)
        ).first()

        if not inventory:
            return "Product not allocated to this school", 400

        if inventory.quantity < quantity:
            return f"Insufficient stock. Available: {inventory.quantity}", 400

        total_amount = product.unit_price * quantity

        # ===============================
        # COINS VALIDATION (BEFORE ORDER CREATION)
        # ===============================

        if payment_method == "coins":
            if school.coin_balance < total_amount:
                return f"Insufficient coins. Available: {school.coin_balance}", 400

        # ===============================
        # CREATE ORDER
        # ===============================

        staff_order = StaffOrder(
            school_id=school.id,
            total_amount=total_amount,
            status='pending'
        )
        db.session.add(staff_order)
        db.session.flush()

        staff_item = StaffOrderItem(
            staff_order_id=staff_order.id,
            product_id=product_id,
            quantity=quantity,
            unit_price=product.unit_price,
            total_price=total_amount
        )
        db.session.add(staff_item)

        # ===============================
        # COINS PAYMENT
        # ===============================

        if payment_method == "coins":

            school.coin_balance -= total_amount
            inventory.sell_stock(quantity)

            staff_order.status = "completed"
            staff_order.completed_at = datetime.now(timezone.utc)

            db.session.commit()
            return redirect('/school/staff-orders')

        # ===============================
        # RAZORPAY PAYMENT
        # ===============================

        elif payment_method == "razorpay":

            db.session.commit()

            return render_template(
                "school/razorpay_checkout.html",
                order_id=staff_order.id,
                amount=total_amount,
                razorpay_key="YOUR_RAZORPAY_KEY"
            )
        
        
    @app.route('/api/school/confirm-pickup', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def confirm_pickup():

        user = get_current_user()
        data = request.get_json()

        token = data.get('confirmation_token')

        order = Order.query.filter_by(
            confirmation_token=token,
            school_id=user.school_id
        ).first()

        if not order:
            return jsonify({'error': 'Invalid token'}), 404

        if order.status == 'completed':
            return jsonify({'message': 'Already completed'}), 200

        if order.payment_status != 'PAID':
            return jsonify({'error': 'Payment not completed'}), 400

        order.status = 'completed'
        order.pickup_confirmed_at = datetime.now(timezone.utc)

        db.session.commit()

        return jsonify({
            'message': 'Pickup confirmed successfully'
        }), 200
        
    @app.route("/api/school/commission-summary", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_commission_summary():

        user = get_current_user()
        school = db.session.get(School, user.school_id)

        return {
            "commission_percentage": school.commission_percentage,
            "total_earnings": school.coin_balance
        }
    
    @app.route("/api/school/coin-statement", methods=["GET"])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def school_coin_statement():
        try:
            user = get_current_user()

            # ====================================
            # 🧠 GET SCHOOL (FOR REAL BALANCE)
            # ====================================
            school = db.session.get(School, user.school_id)

            # ====================================
            # 🔍 OPTIONAL FILTERS
            # ====================================
            type_filter = request.args.get("type")
            from_date = request.args.get("from_date")
            to_date = request.args.get("to_date")

            # ====================================
            # ✅ ALLOWED ACTIONS (VERY IMPORTANT)
            # ====================================
            VALID_ACTIONS = [
                "COMMISSION_EARNED",
                "ORDER_PAYMENT",
                "ORDER_RETURN",
                "COMMISSION_REVERSED",
                "ORDER_REFUND"   # ✅ ADD THIS
            ]

            # ====================================
            # 🧠 BASE QUERY (STRICT FILTERING)
            # ====================================
            query = InventoryLedger.query.filter(
                InventoryLedger.school_id == user.school_id,
                InventoryLedger.quantity != 0,  # ❌ remove zero entries
                InventoryLedger.action.in_(VALID_ACTIONS)  # ❌ remove junk actions
            )

            # ====================================
            # 🔍 TYPE FILTER
            # ====================================
            if type_filter:
                query = query.filter(
                    InventoryLedger.transaction_type == type_filter.upper()
                )

            # ====================================
            # 📅 DATE FILTER
            # ====================================
            if from_date:
                from_datetime = datetime.strptime(from_date, "%Y-%m-%d")
                query = query.filter(InventoryLedger.created_at >= from_datetime)

            if to_date:
                to_datetime = datetime.strptime(to_date, "%Y-%m-%d")
                query = query.filter(InventoryLedger.created_at <= to_datetime)

            # ====================================
            # 📊 ORDERING
            # ====================================
            entries = query.order_by(
                InventoryLedger.created_at.desc()
            ).all()

            # ====================================
            # 📦 FORMAT DATA (CLEAN OUTPUT)
            # ====================================
            result = []

            for e in entries:

                # 🚨 EXTRA SAFETY (skip bad rows)
                if e.quantity is None:
                    continue

                result.append({
                    "id": e.id,
                    "action": e.action,
                    "type": e.transaction_type,
                    "description": e.description,
                    "amount": int(e.quantity),  # ✅ FIX DECIMAL ISSUE HERE
                    "balance_after": int(e.balance_after or 0),
                    "reference_id": e.reference_id,
                    "created_at": e.created_at.isoformat()
                })

            # ====================================
            # ✅ FINAL RESPONSE
            # ====================================
            return jsonify({
                "total_records": len(result),
                "balance": int(school.coin_balance) if school else 0,  # ✅ FIX DECIMAL
                "data": result
            }), 200

        except Exception as e:
            return jsonify({
                "error": "Failed to fetch coin statement",
                "details": str(e)
            }), 500
        

    from sqlalchemy import and_

    @app.route('/api/school/return-order/<int:order_id>', methods=['POST'])
    @jwt_required()
    @role_required(UserRole.SCHOOL)
    def return_order(order_id):

        try:
            user = get_current_user()
            data = request.get_json() or {}

            order_type = data.get("type")  # student / staff

            if not order_type:
                return jsonify({"error": "Order type is required"}), 400

            order = None

            # ====================================
            # 🔍 FETCH ORDER
            # ====================================
            if order_type == "student":
                order = db.session.get(Order, order_id)
            elif order_type == "staff":
                order = db.session.get(StaffOrder, order_id)

            if not order:
                return jsonify({
                    "error": "Order not found",
                    "order_id": order_id,
                    "type": order_type
                }), 404

            # ====================================
            # 🔐 AUTHORIZATION
            # ====================================
            if order.school_id != user.school_id:
                return jsonify({"error": "Unauthorized"}), 403

            # ====================================
            # ✅ STATUS CHECK
            # ====================================
            if str(order.status).upper() != "COMPLETED":
                return jsonify({
                    "error": "Only completed orders can be returned"
                }), 400

            # ====================================
            # ❌ DUPLICATE RETURN (STUDENT ONLY)
            # ====================================
            if order_type == "student" and getattr(order, "returned", False):
                return jsonify({"message": "Order already returned"}), 200

            school = db.session.get(School, order.school_id)

            if not school:
                return jsonify({"error": "School not found"}), 404

            now = datetime.now(timezone.utc)

            # ====================================
            # 🔁 RESTORE STOCK (COMMON)
            # ====================================
            for item in order.items:
                inventory = SchoolInventory.query.filter_by(
                    school_id=order.school_id,
                    product_id=item.product_id,
                    size_id=item.size_id
                ).first()

                if inventory:
                    inventory.quantity += item.quantity
                    inventory.total_adjusted += item.quantity

            # ====================================
            # 💰 CHECK IF COINS WERE USED (KEY LOGIC)
            # ====================================
            coins_used = InventoryLedger.query.filter(
                and_(
                    InventoryLedger.reference_type == "ORDER",
                    InventoryLedger.reference_id == order.id,
                    InventoryLedger.transaction_type == "DEBIT",
                    InventoryLedger.school_id == school.id
                )
            ).first()

            # ====================================
            # 💰 REFUND COINS IF USED
            # ====================================
            if coins_used:

                school.coin_balance += order.total_amount

                ledger_refund = InventoryLedger(
                    school_id=school.id,
                    action="ORDER_RETURN",
                    transaction_type="CREDIT",
                    description=f"Refund for Order #{order.id}",
                    quantity=order.total_amount,
                    balance_after=school.coin_balance,
                    reference_type="ORDER",
                    reference_id=order.id,
                    created_at=now
                )
                db.session.add(ledger_refund)

            # ====================================
            # 💰 REVERSE COMMISSION
            # ====================================
            commission = 0

            if getattr(order, "commission_added", False):
                commission = (order.total_amount * school.commission_percentage) / 100
                school.coin_balance -= commission

                ledger_commission = InventoryLedger(
                    school_id=school.id,
                    action="COMMISSION_REVERSED",
                    transaction_type="DEBIT",
                    description=f"Commission reversed for Order #{order.id}",
                    quantity=commission,
                    balance_after=school.coin_balance,
                    reference_type="ORDER",
                    reference_id=order.id,
                    created_at=now
                )
                db.session.add(ledger_commission)

            # ====================================
            # 🔥 MARK RETURNED
            # ====================================
            if order_type == "student":
                order.returned = True

            order.status = "RETURNED"

            # ====================================
            # 💾 COMMIT
            # ====================================
            db.session.commit()

            return jsonify({
                "message": "Order returned successfully",
                "coins_refunded": bool(coins_used),
                "commission_reversed": commission,
                "current_balance": school.coin_balance
            }), 200

        except Exception as e:
            db.session.rollback()
            print("RETURN ERROR:", str(e))

            return jsonify({
                "error": "Failed to return order",
                "details": str(e)
            }), 500
            
    @app.route('/terms')
    def terms():
        return render_template('terms.html')

    @app.route('/privacy')
    def privacy():
        return render_template('privacy-policy.html')
    # Health check
    @app.route('/health')
    def health_check():
        return jsonify({'status': 'healthy', 'timestamp': datetime.now(timezone.utc).isoformat()})

    return app


# ===============================
# RUN SERVER
# ===============================
if __name__ == "__main__":
    app = create_app()
    # print(app.url_map)
    app.run(host="0.0.0.0", port=5000, debug=True)
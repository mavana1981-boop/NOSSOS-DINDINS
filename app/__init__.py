import os
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_migrate import Migrate
from dotenv import load_dotenv

load_dotenv()

db = SQLAlchemy()
login_manager = LoginManager()
migrate = Migrate()


def create_app():
    app = Flask(__name__)

    # Database URL - Railway provides DATABASE_URL but with postgres:// prefix
    db_url = os.environ.get("DATABASE_URL", "sqlite:///finapp.db")
    # Força o driver psycopg2 (SQLAlchemy 2.1+ usa psycopg 3 por padrão)
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif db_url.startswith("postgresql://"):
        db_url = db_url.replace("postgresql://", "postgresql+psycopg2://", 1)

    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")
    app.config["SQLALCHEMY_DATABASE_URI"] = db_url
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB upload max
    app.config["UPLOAD_FOLDER"] = os.path.join(app.root_path, "static", "uploads")
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Faça login para acessar esta página."
    login_manager.login_message_category = "warning"

    from app.models import User

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    # Blueprints
    from app.routes.auth import auth_bp
    from app.routes.dashboard import dashboard_bp
    from app.routes.admin import admin_bp
    from app.routes.income import income_bp
    from app.routes.expenses import expenses_bp
    from app.routes.projects import projects_bp
    from app.routes.cashflow import cashflow_bp
    from app.routes.cards import cards_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(income_bp, url_prefix="/rendas")
    app.register_blueprint(expenses_bp, url_prefix="/gastos")
    app.register_blueprint(projects_bp, url_prefix="/projetos")
    app.register_blueprint(cashflow_bp, url_prefix="/fluxo")
    app.register_blueprint(cards_bp, url_prefix="/cartoes")
    from app.routes.payments import payments_bp
    app.register_blueprint(payments_bp, url_prefix="/pagamentos")
    from app.routes.openfinance import openfinance_bp
    app.register_blueprint(openfinance_bp, url_prefix="/open-finance")
    from app.routes.carteira import carteira_bp
    app.register_blueprint(carteira_bp, url_prefix="/carteira")
    from app.routes.planejamento import planejamento_bp
    app.register_blueprint(planejamento_bp, url_prefix="/planejamento")
    from app.routes.investimentos import investimentos_bp
    app.register_blueprint(investimentos_bp, url_prefix="/investimentos")

    # Filtros e context processors
    from app.utils import register_filters, register_context

    register_filters(app)
    register_context(app)

    # Scheduler para aportes automáticos
    from app.scheduler import start_scheduler

    start_scheduler(app)

    import json as _json
    @app.template_filter("fromjson")
    def fromjson_filter(s):
        try:
            return _json.loads(s)
        except Exception:
            return {}

    return app

"""Flask-AppBuilder login, account administration and WorkBuddy authorization."""
from __future__ import annotations

import hmac
import logging
import os
import secrets
import stat
import time
from ipaddress import IPv4Address
from pathlib import Path

from flask import (
    Flask, Response, abort, g, jsonify, redirect, render_template_string, request, send_from_directory, session, url_for,
)
from flask_appbuilder import AppBuilder, IndexView, expose
from flask_appbuilder.const import AUTH_DB
from flask_appbuilder.models.sqla.base import SQLA
from flask_appbuilder.security.sqla.manager import SecurityManager
from flask_appbuilder.security.views import UserDBModelView as FABUserDBModelView
from flask_login import current_user, logout_user, user_logged_in
from flask_wtf import CSRFProtect
from flask_wtf.csrf import generate_csrf
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash

from checkin import atomic
from console_routes import dispatch_console_api
from health import HealthProber, register_health_routes
from controller import Controller, WEB_DATA, private_read, private_write

STATIC = Path(__file__).resolve().parent / "static"
# S3-01：新控制台（frontend/apps/web）构建产物在宿主机与镜像内的同一落点，由 pnpm --dir frontend run build 生成（vite outDir）。
WEB_DIST = STATIC / "dist"
VIEW = "WorkBuddy"
READ_ONLY = "WorkBuddy Read Only"
LEGACY_INITIAL_PASSWORD = "123456"
BOOTSTRAP_FILE = "permissions-bootstrap"
GENERATED_BOOTSTRAP_MARKER = "# WorkBuddy generated bootstrap"
BOOTSTRAP_FILE_ERROR = "请在私有数据目录 data/web/permissions-bootstrap 配置 12 至 256 个字符的初始密码（文件权限 0600）"
BOOTSTRAP_PENDING = {"generated", "legacy"}
BOOTSTRAP_PUBLIC_ENDPOINTS = {"appbuilder.static", "livez", "healthz", "readyz", "provider_script", "usage_script", "vue_runtime_script"}
SESSION_MAX_SECONDS = 8 * 3600
SECURITY_AUDIT = logging.getLogger("workbuddy.security.audit")
SECURITY_AUDIT.setLevel(logging.INFO)
PERMISSIONS = {
    ("GET", "summary"): "status",
    ("GET", "media/status"): "media",
    ("GET", "usage"): "status",
    ("GET", "text/tasks"): "status",
    ("POST", "usage/refresh"): "usage_refresh",
    ("GET", "session"): "accounts",
    ("GET", "hermes/key"): "keys",
    ("GET", "providers"): "providers",
    ("POST", "providers/add"): "providers",
    ("POST", "providers/edit"): "providers",
    ("POST", "providers/remove"): "providers",
    ("POST", "accounts"): "accounts",
    ("POST", "accounts/move"): "accounts",
    ("POST", "accounts/promote"): "accounts",
    ("POST", "accounts/remove"): "accounts",
    ("POST", "session/cancel"): "accounts",
    ("POST", "labels"): "accounts",
    ("POST", "reserve"): "accounts",
    ("POST", "reserve/all"): "accounts",
    ("POST", "pins"): "accounts",
    ("POST", "order"): "accounts",
    ("POST", "checkin/manual"): "checkin",
    ("POST", "checkin/all"): "checkin",
    ("POST", "checkin"): "checkin",
    ("POST", "checkin/settings"): "checkin_settings",
}


class UserDBModelView(FABUserDBModelView):
    formatters_columns = {
        **(FABUserDBModelView.formatters_columns or {}),
        "active": lambda value: "是" if value else "否",
    }


def _exclude_fab_identity_messages(record: logging.LogRecord) -> bool:
    # Keep other FAB diagnostics, but not submitted or stored user identifiers.
    return record.msg not in {"Login Failed for user: %s", "Updated user %s"}


for _name in ("flask_appbuilder.security.manager", "flask_appbuilder.security.sqla.manager"):
    logging.getLogger(_name).addFilter(_exclude_fab_identity_messages)


class ConsoleSecurityManager(SecurityManager):
    userdbmodelview = UserDBModelView

    def auth_user_db(self, username, password):
        user = super().auth_user_db(username, password)
        SECURITY_AUDIT.info("login_success" if user is not None else "login_failure")
        return user

    def reset_password(self, userid, password):
        user = self.get_user_by_id(userid)
        before = user.password
        super().reset_password(userid, password)
        if user.password != before:
            SECURITY_AUDIT.info("password_rotated")


class SecurityIndex(IndexView):
    route_base = "/security"

    @expose("/")
    def index(self):
        if not current_user.is_authenticated or not current_user.is_active:
            return redirect(url_for("AuthDBView.login"))
        return super().index()


def _signing_key(path: Path) -> str:
    try:
        return private_read(path).strip()
    except FileNotFoundError:
        key = secrets.token_urlsafe(48)
        private_write(path, key + "\n")
        return key


def _read_bootstrap(path: Path) -> tuple[str, bool]:
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8") as handle:
            mode = os.fstat(handle.fileno()).st_mode
            if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
                raise RuntimeError(BOOTSTRAP_FILE_ERROR)
            lines = handle.read(1024).splitlines()
            generated = len(lines) == 2 and lines[1] == GENERATED_BOOTSTRAP_MARKER
            if len(lines) != 1 and not generated:
                raise RuntimeError(BOOTSTRAP_FILE_ERROR)
            return lines[0].strip(), generated
    except FileNotFoundError:
        raise
    except (OSError, UnicodeError):
        raise RuntimeError(BOOTSTRAP_FILE_ERROR) from None


def _fresh_bootstrap(path: Path, explicit: str | None, loopback: bool) -> tuple[str, str]:
    try:
        password, generated = _read_bootstrap(path)
    except FileNotFoundError:
        if explicit is None and loopback:
            password = secrets.token_urlsafe(32)
            # Publish a complete file before seeding SQLite, so an interrupted seed can reuse it.
            atomic(path, f"{password}\n{GENERATED_BOOTSTRAP_MARKER}\n".encode("ascii"))
            return password, "generated"
        password, generated = (explicit or "").strip(), False
    if not 12 <= len(password) <= 256 or generated and not loopback:
        raise RuntimeError(BOOTSTRAP_FILE_ERROR)
    return password, "generated" if generated else "ready"


def _remove_generated_bootstrap(path: Path, previous_password: str) -> None:
    try:
        if _read_bootstrap(path) == (previous_password, True):
            path.unlink()
    except (OSError, RuntimeError):
        # The database change has committed and the file no longer grants access.
        pass


def _bootstrap_state(db_session):
    return db_session.execute(text("SELECT user_id, phase FROM wb_initial_admin")).one_or_none()


def _initialize(appbuilder: AppBuilder, db: SQLA, password: str | None, bootstrap_path: Path,
                loopback: bool) -> None:
    sm = appbuilder.sm
    session = db.session
    admin_role = sm.find_role("Admin")
    for action in sorted(set(PERMISSIONS.values())):
        permission = sm.add_permission_view_menu("can_" + action, VIEW)
        sm.add_permission_role(admin_role, permission)
    if sm.find_role(READ_ONLY) is None:
        role = sm.add_role(READ_ONLY)
        sm.add_permission_role(role, sm.find_permission_view_menu("can_status", VIEW))
    session.commit()

    # Serialize file creation and database seeding across initialization attempts.
    session.execute(text("BEGIN IMMEDIATE"))
    session.execute(text("CREATE TABLE IF NOT EXISTS wb_initial_admin "
                         "(user_id INTEGER PRIMARY KEY, phase TEXT NOT NULL)"))
    columns = session.execute(text("PRAGMA table_info(wb_initial_admin)"))
    if "phase" not in {column.name for column in columns}:
        session.execute(text("ALTER TABLE wb_initial_admin ADD COLUMN phase TEXT NOT NULL DEFAULT 'legacy'"))
    previous = _bootstrap_state(session)
    phase = previous.phase if previous else "ready"
    admin = sm.get_user_by_id(previous.user_id) if previous and previous.user_id else sm.find_user(username="admin")
    if previous and previous.user_id and admin is None and phase in BOOTSTRAP_PENDING:
        raise RuntimeError("找不到待修改初始密码的管理员")
    # A renamed administrator (or a deliberately removed one) is not a fresh install.
    if admin is None and previous is None and not session.query(sm.user_model.id).first():
        password, phase = _fresh_bootstrap(bootstrap_path, password, loopback)
        admin = sm.user_model(username="admin", first_name="WorkBuddy", last_name="Admin",
                              email="admin@example.invalid", active=True, roles=[admin_role],
                              password=generate_password_hash(password))
        session.add(admin)
        session.flush()
    elif admin is not None and phase != "generated":
        if check_password_hash(admin.password, LEGACY_INITIAL_PASSWORD):
            phase = "legacy"
        elif phase == "legacy":
            phase = "ready"
    elif previous and not previous.user_id:
        phase = "ready"

    if phase in BOOTSTRAP_PENDING and not loopback:
        raise RuntimeError("请先在本机修改初始密码，再启用局域网访问")
    state = (admin.id if admin is not None and phase != "ready" else 0, phase)
    if previous is None:
        session.execute(text("INSERT INTO wb_initial_admin (user_id, phase) VALUES (:id, :phase)"),
                        {"id": state[0], "phase": phase})
    elif previous != state:
        session.execute(text("UPDATE wb_initial_admin SET user_id = :id, phase = :phase"),
                        {"id": state[0], "phase": phase})
    session.commit()


def build_permissions_app(controller: Controller, web_data: Path, *, bootstrap_password: str | None, bind_ip: str) -> Flask:
    app = Flask(__name__, static_folder=None)
    loopback = IPv4Address(bind_ip).is_loopback
    bootstrap_path = web_data / BOOTSTRAP_FILE
    app.config.update(
        SECRET_KEY=_signing_key(web_data / "permissions.secret"),
        SQLALCHEMY_DATABASE_URI="sqlite:///" + str(web_data / "permissions.sqlite3"),
        AUTH_TYPE=AUTH_DB,
        APP_NAME="WorkBuddy 权限管理",
        BABEL_DEFAULT_LOCALE="zh",
        BABEL_TRANSLATION_DIRECTORIES="translations",
        LANGUAGES={"zh": {"flag": "cn", "name": "简体中文"}},
        AUTH_USER_REGISTRATION=False,
        AUTH_RATE_LIMITED=True,
        AUTH_RATE_LIMIT="10 per minute",
        SESSION_COOKIE_NAME="wb_permissions",
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_HTTPONLY=True,
        LOGOUT_REDIRECT_URL="/login/",
        MAX_CONTENT_LENGTH=1_000_000,
        # 控制台页面的 CSRF token 由 GET / 渲染进 meta，前端不会自动轮换；
        # 默认 3600s 过期会让开着超一小时的页面所有 POST（备注/移动/签到等）
        # 全部 400。生命周期跟随 session cookie 即可，token 单独过期反而制造假故障。
        WTF_CSRF_TIME_LIMIT=None,
    )
    @app.before_request
    def use_chinese_locale():
        if session.get("locale") != "zh":
            session["locale"] = "zh"

    db = SQLA(app)

    def password_revision(user):
        return hmac.digest(app.secret_key.encode(), user.password.encode(), "sha256").hex()

    def clear_browser_login():
        session.clear()
        # Flask-Login must be allowed to add a remember-cookie deletion marker.
        logout_user()

    @app.before_request
    def enforce_bootstrap():
        if request.endpoint in BOOTSTRAP_PUBLIC_ENDPOINTS:
            return
        if current_user.is_authenticated:
            issued = session.get("wb_login_at")
            revision = session.get("wb_password_revision")
            if (not isinstance(issued, int) or not 0 <= int(time.time()) - issued < SESSION_MAX_SECONDS
                    or not isinstance(revision, str) or not hmac.compare_digest(revision, password_revision(current_user))):
                clear_browser_login()
                if request.path.startswith("/api/"):
                    return jsonify(error="请先登录"), 401
        state = g.bootstrap_state = _bootstrap_state(db.session)
        if state.phase not in BOOTSTRAP_PENDING:
            return
        if request.endpoint in {"AuthDBView.login", "login_alias"}:
            return
        authenticated = current_user.is_authenticated and current_user.is_active
        if authenticated and request.endpoint == "AuthDBView.logout":
            return
        if request.endpoint == "initial_password" and authenticated and current_user.id == state.user_id:
            return
        if request.path.startswith("/api/") and not authenticated:
            return jsonify(error="请先登录"), 401
        if request.path.startswith(("/api/", "/panel/api/")) or request.endpoint == "media_mcp":
            return jsonify(error="请先修改初始密码"), 403
        if request.method in {"GET", "HEAD"}:
            if not authenticated:
                return redirect(url_for("AuthDBView.login"))
            if current_user.id == state.user_id:
                return redirect(url_for("initial_password"))
        abort(403)

    @user_logged_in.connect_via(app)
    def record_browser_login(_app, user):
        session["wb_login_at"] = int(time.time())
        session["wb_password_revision"] = password_revision(user)

    csrf = CSRFProtect(app)
    with app.app_context():
        builder = AppBuilder(app, db.session, indexview=SecurityIndex, security_manager_class=ConsoleSecurityManager)
        _initialize(builder, db, bootstrap_password, bootstrap_path, loopback)
        builder.add_link("返回控制台", href="/")

    def allowed(action: str) -> bool:
        return (
            current_user.is_authenticated and current_user.is_active
            and builder.sm.has_access("can_" + action, VIEW)
        )

    @app.route("/initial-password", methods=["GET", "POST"])
    def initial_password():
        if not current_user.is_authenticated or not current_user.is_active:
            return redirect(url_for("AuthDBView.login"))
        phase = g.bootstrap_state.phase
        pending = phase in BOOTSTRAP_PENDING
        minimum = 12 if pending else 6
        message = ""
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin and origin != request.host_url.rstrip("/"):
                abort(403)
            old = request.form.get("current_password", "")
            new = request.form.get("new_password", "")
            if len(old) > 256 or not check_password_hash(current_user.password, old):
                message = "当前密码错误"
            elif not minimum <= len(new) <= 256 or new in (old, LEGACY_INITIAL_PASSWORD):
                message = f"请设置 {minimum} 至 256 字符的新密码，且不能与当前或历史默认密码相同"
            else:
                if pending:
                    result = db.session.execute(text(
                        "UPDATE wb_initial_admin SET phase = 'rotated' WHERE user_id = :id AND phase = :phase"
                    ), {"id": current_user.id, "phase": phase})
                    if result.rowcount != 1:
                        db.session.rollback()
                        abort(409)
                current_user.password = generate_password_hash(new)
                db.session.commit()
                SECURITY_AUDIT.info("password_rotated")
                if phase == "generated":
                    _remove_generated_bootstrap(bootstrap_path, old)
                clear_browser_login()
                return redirect(url_for("AuthDBView.login"))
        return render_template_string("""
<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>修改控制台密码</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; background: #0d1117; color: #e6edf3; font: 16px/1.5 system-ui, sans-serif; }
  main { max-width: 32rem; margin: 3rem auto; padding: 1.25rem; }
  h1 { margin: 0 0 1rem; font-size: 1.5rem; }
  label { display: grid; gap: .35rem; }
  input, button { min-height: 44px; font: inherit; color: inherit; background: #161b22;
                  border: 1px solid #8b949e; border-radius: 7px; padding: 6px 12px; }
  button { cursor: pointer; border-color: #58a6ff; }
  [role="alert"] { color: #ffa198; }
  a { color: #79c0ff; }
</style></head>
<body><main><h1>修改控制台密码</h1>
{% if message %}<p role="alert">{{ message }}</p>{% endif %}
<form method="post">
<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
<p><label>当前密码 <input name="current_password" type="password" autocomplete="current-password" required></label></p>
<p><label>新密码 <input name="new_password" type="password" autocomplete="new-password" minlength="{{ minimum }}" maxlength="256" required></label></p>
<button type="submit">保存密码</button>
</form><p><a href="{{ url_for('AuthDBView.logout') }}">退出</a>{% if not pending %} · <a href="/">返回控制台</a>{% endif %}</p>
</main></body></html>
""", message=message, minimum=minimum, pending=pending)

    @app.route("/login")
    def login_alias():
        return redirect(url_for("AuthDBView.login"))

    register_health_routes(app, controller, HealthProber())

    def console_guard(next_url: str):
        # 旧入口 / 与新入口 /v2/ 共用：登录 + status 权限；未登录交回服务端登录页（按 next 回跳）。
        if not current_user.is_authenticated or not current_user.is_active:
            return redirect(url_for("AuthDBView.login", next=next_url))
        if not allowed("status"):
            abort(403)
        return None

    def render_console(path: Path):
        # 会话 CSRF 令牌注入 meta，前端 POST 时读取放入 X-CSRFToken（同旧入口）。
        page = path.read_text(encoding="utf-8")
        return page.replace('name="wb-csrf" content=""', f'name="wb-csrf" content="{generate_csrf()}"', 1)

    @app.get("/")
    @app.get("/index.html")
    def console():
        return console_guard("/") or render_console(STATIC / "index.html")

    # S3-01 新控制台（Vue 3 + TS + Vite，TDesign 深色）：旁路入口 /v2/，旧入口保留至对照通过。
    # 产物由宿主机 pnpm build 生成到 app/static/dist（镜像内无 node，随 COPY app/ 进镜像），
    # 页面由 Flask 同源提供，Cookie/CSRF/RBAC 与旧入口完全一致，不新增任何 JSON 端点。
    @app.get("/v2/")
    @app.get("/v2/index.html")
    def console_v2():
        # 先鉴权再检查产物：未登录一律交回登录页，不向匿名请求暴露构建状态。
        denied = console_guard("/v2/")
        if denied is not None:
            return denied
        page = WEB_DIST / "index.html"
        if not page.is_file():
            return abort(404, description="新控制台尚未构建：pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend run build")
        return render_console(page)

    @app.get("/v2/assets/<path:asset>")
    def console_v2_asset(asset):
        # 仅放行 assets/ 下带内容哈希的构建产物；send_from_directory 自带目录穿越防护。
        # 与页面同权限，避免匿名下载应用包；缓存策略由 after_request 统一 no-store。
        denied = console_guard("/v2/")
        if denied is not None:
            return denied
        return send_from_directory(WEB_DIST / "assets", asset)

    @app.get("/providers.js")
    def provider_script():
        return (
            (STATIC / "providers.js").read_text(encoding="utf-8"), 200,
            {"Content-Type": "text/javascript; charset=utf-8"},
        )

    @app.get("/usage.js")
    def usage_script():
        return (
            (STATIC / "usage.js").read_text(encoding="utf-8"), 200,
            {"Content-Type": "text/javascript; charset=utf-8"},
        )

    @app.get("/vendor/vue.global.prod.js")
    def vue_runtime_script():
        # 导航等页面骨架由本地打包的 Vue 3 运行时驱动；随镜像内置，不依赖 CDN。
        return (
            (STATIC / "vendor" / "vue.global.prod.js").read_text(encoding="utf-8"), 200,
            {"Content-Type": "text/javascript; charset=utf-8"},
        )

    @app.get("/usage/dashboard")
    def usage_dashboard_page():
        # 交互式看板 HTML 由控制台刷新所跑的 ETL 写入 WEB_DATA；与本页 /api/usage
        # 同权限（登录 + status），未生成或文件损坏时给出可操作的提示页而非裸 404。
        if not current_user.is_authenticated or not current_user.is_active:
            return redirect(url_for("AuthDBView.login", next="/usage/dashboard"))
        if not allowed("status"):
            abort(403)
        hint = ("<!doctype html><meta charset='utf-8'><title>用量看板</title>"
                "<p style=\"font:15px/1.6 sans-serif;padding:2rem\">"
                "看板尚未生成：回到控制台「用量复盘」点击「刷新数据」，成功后再打开本页。</p>")
        # 用量页通过 iframe 内嵌本页；ETL 重生成后前端用 ?t= 强拉，no-store 保证
        # 任何入口（内嵌 / 全屏标签）都拿到最新生成结果而非浏览器缓存。
        headers = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}
        try:
            page = (WEB_DATA / "usage_dashboard.html").read_text(encoding="utf-8")
        except OSError:
            return hint, 404, headers
        if "__DATA__" in page or "<html" not in page[:512].lower():
            return hint, 404, headers
        return page, 200, headers

    @app.route("/panel/", defaults={"resource": ""},
               methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    @app.route("/panel/<path:resource>",
               methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    def media_panel(resource):
        if not current_user.is_authenticated or not current_user.is_active:
            if resource.startswith("api/"):
                return jsonify(error="请先登录主控制台"), 403
            return redirect(url_for("AuthDBView.login", next=request.full_path))
        if not allowed("media"):
            abort(403)
        if request.method not in {"GET", "HEAD"}:
            if request.headers.get("Origin") != request.host_url.rstrip("/"):
                return jsonify(error="跨站请求被拒绝"), 403
        status, body, headers = controller.media_proxy(
            method=request.method,
            resource=resource,
            query_string=request.query_string,
            content_type=request.content_type or "",
            body=request.get_data(cache=False),
        )
        return Response(body, status=status, headers=headers)

    # 上游面板没有主控制台的 CSRF token；会话、media 权限和严格同源校验在上方执行。
    csrf.exempt(media_panel)

    @app.route("/mcp", methods=["GET", "POST", "DELETE", "OPTIONS"])
    def media_mcp():
        # 统一入口：把 wb2api 的 MCP 端点透传到 18080。调用方是本机程序（Hermes MCP 客户端），
        # 不是浏览器，因此不要求控制台登录、不做同源校验；鉴权完全由上游 wb2api 校验
        # Authorization（Hermes 配置自带 Bearer），缺省时服务端注入内部密钥兜底。
        if not request.headers.get("Authorization"):
            return jsonify(error="缺少媒体网关访问密钥"), 401
        # waitress 3 exposes a disconnect probe; other servers fall back to the
        # legacy blocking wait inside the controller.
        status, body, headers = controller.media_mcp(
            method=request.method,
            body=request.get_data(cache=False),
            content_type=request.content_type or "",
            forward_headers={
                "Authorization": request.headers.get("Authorization") or "",
                "Accept": request.headers.get("Accept") or "",
                "Mcp-Session-Id": request.headers.get("Mcp-Session-Id") or "",
                "MCP-Protocol-Version": request.headers.get("MCP-Protocol-Version") or "",
            },
            disconnected=request.environ.get("waitress.client_disconnected"),
        )
        try:
            return Response(body, status=status, headers=headers, direct_passthrough=True)
        except BaseException:
            # WSGI cannot close a stream that the route never handed off.
            try:
                close = getattr(body, "close", None)
                if close is not None:
                    close()
            except Exception:
                # A cleanup failure must not replace the response construction error.
                pass
            raise

    csrf.exempt(media_mcp)

    @app.route("/api/<path:resource>", methods=["GET", "POST"])
    def api(resource):
        if not current_user.is_authenticated or not current_user.is_active:
            return jsonify(error="请先登录"), 401
        action = PERMISSIONS.get((request.method, resource))
        if action is None:
            return jsonify(error="接口不存在"), 404
        if not allowed(action):
            return jsonify(error="当前角色没有此操作权限"), 403
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin and origin != request.host_url.rstrip("/"):
                return jsonify(error="跨站请求被拒绝"), 403
        body = request.get_json(silent=True) if request.method == "POST" else {}
        if not isinstance(body, dict):
            return jsonify(error="请求体必须是 JSON 对象"), 400
        try:
            code, result = dispatch_console_api(controller, request.method, "/api/" + resource,
                                                request.args.to_dict(flat=False), body)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if resource == "summary":
            result = dict(result)
            capabilities = {name: allowed(name) for name in set(PERMISSIONS.values())}
            capabilities["admin"] = builder.sm.has_access("can_list", "UserDBModelView")
            capabilities["initialPassword"] = False
            result["permissions"] = capabilities
            if not capabilities["accounts"]:
                result["sessions"] = []
            if not capabilities["keys"]:
                result["hermes"] = dict(result["hermes"], keyMasked="", hasKey=False)
        return jsonify(result), code

    @app.after_request
    def prevent_caching(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    return app

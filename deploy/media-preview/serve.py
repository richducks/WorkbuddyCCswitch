import os,sys
from pathlib import Path
from types import SimpleNamespace
from werkzeug.serving import make_server
sys.path.insert(0,'/preview')
sys.path.insert(0,'/app/app')
from browser_fixture import create_fixture_app
from controller import Controller
# Fixture retains production login/RBAC/CSRF and all data lives in the preview container.
# Real isolated media-panel proxy; no production credentials or data mounts.
import browser_fixture
original=browser_fixture.create_fixture_app
import permissions
real_build=permissions.build_permissions_app
def build(controller,*args,**kwargs):
    controller.media_status=lambda: Controller.media_status(controller)
    controller.media_proxy=lambda **kw: Controller.media_proxy(controller,**kw)
    return real_build(controller,*args,**kwargs)
permissions.build_permissions_app=build
state=Path('/tmp/preview-state');state.mkdir(mode=0o700,exist_ok=True)
app=create_fixture_app(state,bootstrap_password=Path('/preview-secret/password').read_text().strip())
# Cookies are scoped by hostname/path, not TCP port. Never share names with production.
app.config.update(SESSION_COOKIE_NAME='wb_permissions_media_preview', REMEMBER_COOKIE_NAME='wb_remember_media_preview')
make_server('0.0.0.0',8080,app,threaded=True).serve_forever()

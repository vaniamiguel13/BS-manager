"""Access by business area and the menu that depends on it."""
import re

import pytest
from sqlalchemy.exc import IntegrityError

from app import db
from app.models import AreaAccess, User
from app.utils import area_required

from test_resilience import login, staff  # noqa: F401


def form(**values):
    return {"name": "Worker", "email": "worker@example.invalid", "vacation_days": "22", "active": "1",
            "color": "#3b82f6", **values}


def grant(app, user_id, **areas):
    return login(app, "admin").post(f"/admin/utilizadores/{user_id}", data=form(
        areas_present="1", **{"area_" + area: level for area, level in areas.items()}))


def stored(app, user_id):
    with app.app_context():
        return {access.area: access.level for access in AreaAccess.query.filter_by(user_id=user_id)}


def test_levels_and_default(staff):  # noqa: F811
    app, ids = staff
    assert grant(app, ids["worker"], comercial="ver", financas="editar").status_code == 302
    with app.app_context():
        worker, other, admin = (db.session.get(User, ids[name]) for name in ("worker", "other", "admin"))
        assert worker.can("comercial") and not worker.can("comercial", edit=True)
        assert worker.can("financas") and worker.can("financas", edit=True)
        assert not worker.can("pessoas")
        assert not any(other.can(area) for area in AreaAccess.AREAS)
        assert all(admin.can(area, edit=True) for area in AreaAccess.AREAS)
        with pytest.raises(ValueError):
            admin.can("sales")


def test_protected_page_follows_the_saved_access(staff):  # noqa: F811
    app, ids = staff
    app.add_url_rule("/probe", "probe", area_required("comercial")(lambda: "seen"))
    app.add_url_rule("/probe/edit", "probe_edit", area_required("comercial", edit=True)(lambda: "changed"))
    worker = login(app)
    assert app.test_client().get("/probe").status_code == 403
    assert worker.get("/probe").status_code == 403
    grant(app, ids["worker"], comercial="ver")
    assert (worker.get("/probe").status_code, worker.get("/probe/edit").status_code) == (200, 403)
    grant(app, ids["worker"], comercial="editar")
    assert worker.get("/probe/edit").status_code == 200
    grant(app, ids["worker"])
    assert worker.get("/probe").status_code == 403


def test_invalid_level_is_refused_and_other_forms_keep_access(staff):  # noqa: F811
    app, ids = staff
    grant(app, ids["worker"], pessoas="ver")
    response = grant(app, ids["worker"], pessoas="tudo")
    assert response.status_code == 400 and "Escolha um acesso válido" in response.text
    # A page opened before this version does not send the areas.
    assert login(app, "admin").post(f"/admin/utilizadores/{ids['worker']}", data=form()).status_code == 302
    assert stored(app, ids["worker"]) == {"pessoas": "ver"}


def test_employees_cannot_change_access(staff):  # noqa: F811
    app, ids = staff
    response = login(app).post(f"/admin/utilizadores/{ids['worker']}", data=form(areas_present="1", area_financas="editar"))
    assert response.status_code == 403 and stored(app, ids["worker"]) == {}


@pytest.mark.parametrize("area,level", [("vendas", "ver"), ("comercial", "tudo")])
def test_database_refuses_unknown_areas_and_levels(staff, area, level):  # noqa: F811
    app, ids = staff
    with app.app_context():
        db.session.add(AreaAccess(user_id=ids["worker"], area=area, level=level))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_menu_shows_administration_only_to_administrators(staff):  # noqa: F811
    app, _ = staff
    page = login(app, "admin").get("/admin/utilizadores").text
    nav = re.search(r'<nav id="workspace-nav".*?</nav>', page, re.S)[0]
    assert nav.count('href="/admin/utilizadores"') == 2  # Once for computers, once inside "Mais" on phones.
    assert nav.count('<summary class="nav-item active">') == 2
    nav = re.search(r'<nav id="workspace-nav".*?</nav>', login(app).get("/calendario/").text, re.S)[0]
    assert "/admin/" not in nav and "Gestão" not in nav and "Mais" in nav
    assert nav.count('<summary class="nav-item active">') == 1

"""Sample data is refused outside a demo, repeatable, and never touches existing records."""
from datetime import date, timedelta

import pytest

from app import db, sample_data
from app.models import (Activity, Announcement, AreaAccess, AttendanceAudit, AttendanceRequest, BankLine, Budget, Charge, ChecklistItem, Contact, Document, DocumentEdition,
                        DocumentReading, Equipment, EquipmentLoan, Event, Expense, Feedback, FollowUp,
                        Grant, GrantDeadline, GrantLine, Invoice, LeaveRequest, Milestone, Notification, Opportunity, Organisation, OrganisationFile, Payment, Pilot, Plan,
                        Project, RecurringCost, SavedFilter, StaffChecklist, StaffRecord, StaffStep, Subscription, Task, TaskComment, TaskEntry, TaskMention, Training, TravelRate, User, WorkSession)
from app.utils import today

from test_resilience import build, login

TABLES = (User, WorkSession, AttendanceAudit, AttendanceRequest, TaskEntry, LeaveRequest, Event, Feedback, AreaAccess,
          Organisation, Contact, Opportunity, Activity, FollowUp, Pilot, OrganisationFile, Plan, Subscription, Charge,
          Invoice, Payment, Expense, TravelRate, RecurringCost, Budget, Grant, GrantLine, GrantDeadline, BankLine,
          Project, Milestone, Task, ChecklistItem, TaskComment, TaskMention,
          StaffRecord, Equipment, EquipmentLoan, Document, DocumentEdition, DocumentReading, Training, StaffChecklist, StaffStep, Announcement, Notification, SavedFilter)


@pytest.fixture
def demo(database_url):
    app, ids = build(database_url, DEMO_INSTANCE=True)
    yield app, ids
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def run(app):
    return app.test_cli_runner().invoke(args=["sample-data"])


def counts(app):
    with app.app_context():
        return [model.query.count() for model in TABLES]


def test_refused_unless_the_instance_is_marked_as_a_demo(demo):
    app, _ = demo
    app.config["DEMO_INSTANCE"] = False
    before = counts(app)
    result = run(app)
    assert result.exit_code == 1 and "only for a demo" in result.output
    assert counts(app) == before


def test_needs_an_active_administrator(demo):
    app, ids = demo
    with app.app_context():
        db.session.get(User, ids["admin"]).active = False
        db.session.commit()
    before = counts(app)
    result = run(app)
    assert result.exit_code == 1 and "create-admin" in result.output
    assert counts(app) == before


def test_fills_every_screen_and_repeating_adds_nothing(demo):
    app, ids = demo
    assert run(app).exit_code == 0
    first = counts(app)
    assert all(first)
    with app.app_context():
        people = User.query.filter(User.email.endswith(sample_data.DOMAIN)).all()
        assert len(people) == len(sample_data.PEOPLE) + 2 and not any(user.is_admin for user in people)
        # Someone who left and someone still without a password.
        assert [user.name for user in people if not user.has_password] == ["Paulo Meireles", "Nádia Sequeira"] and [user.name for user in people if not user.active] == ["Paulo Meireles"]
        assert WorkSession.query.filter(WorkSession.user_id.in_(ids.values())).count() == 0
        assert WorkSession.query.count() == AttendanceAudit.query.count()
        # Nobody is recorded as working during an approved absence.
        for record in LeaveRequest.query.filter_by(status="aprovado"):
            if not record.is_remote:
                assert not any(record.overlaps(item.start.date(), item.start.date())
                               for item in WorkSession.query.filter_by(user_id=record.user_id))
    assert run(app).exit_code == 0
    assert counts(app) == first
    admin = login(app, "admin")
    assert all(admin.get(path).status_code == 200 for path in ("/", "/picagens/", "/tarefas/", "/ferias/", "/calendario/", "/comentarios/", "/organizacoes/",
                                                                   "/organizacoes/1", "/oportunidades/", "/oportunidades/relatorio", "/subscricoes/", "/subscricoes/1",
                                                                   "/subscricoes/planos", "/subscricoes/pagamentos", "/subscricoes/receita", "/despesas/", "/despesas/empresa",
                                                                   "/despesas/1", "/financas/", "/financas/banco", "/financas/orcamentos", "/financas/recorrentes",
                                                                   "/financas/deslocacoes", "/financas/financiamentos/1", "/financas/contabilista", "/faturas/", "/faturas/1",
                                                                   "/projetos/", "/projetos/?vista=cronograma", "/projetos/1", "/projetos/carga", "/projetos/resultados",
                                                                   "/a-fazer/?pessoa=todas", "/a-fazer/1", "/tarefas/semana",
                                                                   "/equipa/", "/equipa/avisos", "/equipa/prazos", "/equipamento/", "/equipamento/4", "/documentos/", "/documentos/1",
                                                                   "/escritorio/", "/picagens/equipa", "/picagens/saldo?user=2", "/picagens/folha?user=5", "/ferias/mapa", "/ferias/feriados",
                                                                   "/ferias/transitar", "/calendario/evento/1", "/calendario/subscrever", "/notificacoes/", "/pesquisar/?q=serra", "/gestao/semana", "/gestao/historico", "/gestao/definicoes", "/gestao/dados-pessoais", "/admin/utilizadores/ligacoes", "/financas/categorias", "/perfil/dois-passos",
                                                                   *(f"/equipa/{person}" for person in range(1, 9))))


def test_sample_absences_still_appear_over_holidays_and_weekends(demo):
    app, ids = demo
    with app.app_context():
        admin = db.session.get(User, ids["admin"])
        people, _ = sample_data._people()
        day = date(2026, 12, 25)  # Friday holiday followed by a weekend.
        assert sample_data._absences(admin, people, day) == len(sample_data.ABSENCES)
        medical = LeaveRequest.query.filter_by(kind=LeaveRequest.MEDICAL).one()
        assert medical.working_days() == 1 and medical.status == LeaveRequest.APPROVED
        assert sample_data._absences(admin, people, day) == 0


def test_running_later_adds_only_the_missing_days(demo, monkeypatch):
    app, _ = demo
    assert run(app).exit_code == 0
    with app.app_context():
        before = {record.id for record in WorkSession.query}
        latest = max(record.start for record in WorkSession.query)
    monkeypatch.setattr(sample_data, "today", lambda: today() + timedelta(days=14))
    # The services refuse work in the future, so only the fill itself is moved forward.
    monkeypatch.setattr("app.services.attendance_requests.utc_now", lambda: latest + timedelta(days=30))
    assert run(app).exit_code == 0
    with app.app_context():
        added = [record for record in WorkSession.query if record.id not in before]
        assert added and before < {record.id for record in WorkSession.query}
        for person in {record.user_id for record in added}:
            days = [record.start for record in WorkSession.query.filter_by(user_id=person)]
            assert len(days) == len(set(days))


def test_login_page_warns_that_a_demo_holds_invented_data(demo):
    app, _ = demo
    assert "Não introduza dados reais" in app.test_client().get("/login").text
    app.config["DEMO_INSTANCE"] = False
    assert "Não introduza dados reais" not in app.test_client().get("/login").text

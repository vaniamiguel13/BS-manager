"""Creating accounts for several people from a CSV file."""
import io

import pytest

from app import db
from app.models import RecordChange, StaffRecord, User

from test_people import team  # noqa: F401
from test_projects import work  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import concurrent, together  # noqa: F401

PAGE = "/admin/utilizadores/importar"
CSV = """Nome;Email;Função;Departamento;Telefone;Responde a;Início;Dias de férias por ano;Horas por dia de trabalho
Ana Nova;ANA@example.invalid;Investigadora;Dados;912 000 000;Bruno Novo;01/04/2026;25;7:30
Bruno Novo;bruno@example.invalid;;;;worker@example.invalid;2026-03-02;;
Worker;worker@example.invalid;Outra função;;;;;;
"""


def send(client, content):
    data = content if isinstance(content, bytes) else content.encode()
    return client.post(PAGE, data={"file": (io.BytesIO(data), "equipa.csv")}, content_type="multipart/form-data")


def confirm(client, content=CSV):
    return client.post(PAGE, data={"confirmed": "1", "text": content})


def test_the_result_is_shown_before_any_account_exists(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    page = send(admin, CSV)
    assert page.status_code == 200 and "Já tem conta. Não muda." in page.text and "Bruno Novo" in page.text and "7h30" in page.text
    with app.app_context():
        assert User.query.filter_by(email="ana@example.invalid").count() == 0
    assert confirm(admin).location == "/admin/utilizadores/ligacoes"
    with app.app_context():
        ana, bruno = (User.query.filter_by(email=f"{name}@example.invalid").one() for name in ("ana", "bruno"))
        assert (ana.vacation_days, ana.daily_minutes, ana.has_password, ana.is_admin, ana.active) == (25, 450, False, False, True)
        assert (ana.record.manager_id, ana.record.job_title, str(ana.record.starts_on), ana.record.phone) == (bruno.id, "Investigadora", "2026-04-01", "912 000 000")
        assert (bruno.vacation_days, bruno.daily_minutes, bruno.record.manager_id) == (22, 480, ids["worker"])
        assert db.session.get(User, ids["worker"]).record is None  # Whoever had an account is left alone.
        assert RecordChange.query.filter_by(kind="user", action="importou").count() == 2
    links = admin.get("/admin/utilizadores/ligacoes").text
    assert links.count("/entrar/") == 2 and "ana@example.invalid" in links
    again = send(admin, CSV).text
    assert "Não há nada de novo neste ficheiro." in again


def test_a_line_with_a_problem_is_named_and_the_others_are_created(team):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    header = "Nome;Email;Responde a;Início;Dias de férias por ano;Horas por dia de trabalho\n"
    lines = {
        ";sem@example.invalid;;;;": "Falta o nome.", "A;not-an-email;;;;": "Email inválido.", "B;b@example.invalid;;31/02/2026;;": "Data de início inválida.",
        "C;c@example.invalid;;;400;": "Indique um direito anual entre 0 e 366 dias.", "D;d@example.invalid;;;;25": "Indique as horas por dia como 8 ou 7:30.", "E;e@example.invalid;Ninguém;;;": "Não encontrámos «Ninguém»",
        "F;f@example.invalid;f@example.invalid;;;": "Uma pessoa não pode responder a si própria.", "G;g@example.invalid;H;;;": "acabaria por responder a si própria", "H;h@example.invalid;G;;;": "acabaria por responder a si própria",
        "I;i@example.invalid;b@example.invalid;;;": "Não encontrámos", "x" * 121 + ";long@example.invalid;;;;": "demasiado longo",
    }
    text = header + "Boa;boa@example.invalid;;;;\n" + "\n".join(lines) + "\nBoa outra vez;boa@example.invalid;;;;\n"
    page = send(admin, text).text
    for line, problem in lines.items():
        assert problem in page, line
    assert "Este email aparece mais de uma vez." in page
    assert confirm(admin, text).status_code == 302
    with app.app_context():
        assert {user.email for user in User.query.filter(User.password_hash == "")} == {"boa@example.invalid"}


@pytest.mark.parametrize("title", ["", "Investigadora"])
def test_rejected_duplicates_cannot_add_staff_details(team, title):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    text = ("Nome;Email;Função;Telefone\n"
            f"Ana;ana@example.invalid;{title};\n"
            "Outra;ANA@example.invalid;Direção;912 000 000\n")
    assert "Este email aparece mais de uma vez." in send(admin, text).text
    assert confirm(admin, text).location == "/admin/utilizadores/ligacoes"
    with app.app_context():
        ana = User.query.filter_by(email="ana@example.invalid").one()
        assert ana.name == "Ana"
        if title:
            assert (ana.record.job_title, ana.record.phone) == (title, "")
        else:
            assert ana.record is None


def test_files_from_excel_and_in_english_work_and_others_are_refused(team):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    assert "João" in send(admin, "Nome;Email\nJoão;joao@example.invalid\n".encode("cp1252")).text
    admin.set_cookie("bs_language", "en")
    template = admin.get("/admin/utilizadores/importar/modelo").text
    page = send(admin, template)
    assert page.status_code == 200 and "Ana Exemplo" in page.text and "Create accounts" in page.text
    admin.set_cookie("bs_language", "pt")
    for bad in ("", "Email\nx@example.invalid\n", 'Nome;Email\n"aberto;x@example.invalid\n', "Nome;Email\n" + "X;x@example.invalid\n" * 501):
        page = send(admin, bad)
        assert page.status_code == 400 and "alert" in page.text or "error" in page.text, bad[:30]
    assert admin.post(PAGE).status_code == 400


def test_account_preview_keeps_spreadsheet_row_numbers_across_blanks(team):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    assert "Falta a coluna «Nome» no cabeçalho da linha 2." in send(admin, "\nEmail\nana@example.invalid\n").text
    text = "\nNome;Email\n" + "; \n" * 500 + "Ana;invalid\nBruno;bruno@example.invalid\n"
    preview = send(admin, text)
    assert preview.status_code == 200 and "Linha 503: Ana" in preview.text
    assert confirm(admin, text).status_code == 302
    with app.app_context():
        assert User.query.filter_by(email="bruno@example.invalid").count() == 1


def test_duplicate_account_headers_do_not_choose_a_different_email(team):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    text = "Nome;Email; EMAIL \nAna;ana@example.invalid;outra@example.invalid\n"
    preview = send(admin, text)
    saved = confirm(admin, text)
    with app.app_context():
        assert User.query.filter(User.email.in_(["ana@example.invalid", "outra@example.invalid"])).count() == 0
    for response in (preview, saved):
        assert response.status_code == 400
        assert "A coluna «Email» aparece mais de uma vez." in response.text
    # Extra spreadsheet columns outside the template are still ignored.
    assert send(admin, "Nome;Email;Extra;Extra\nAna;ana@example.invalid;1;2\n").status_code == 200


@pytest.mark.parametrize("suffix, error", [
    ("", "A linha 2 tem mais colunas do que o cabeçalho."),
    (",", "A linha 2 tem dados na coluna 4, que não tem título."),
])
def test_a_decimal_comma_cannot_truncate_imported_working_hours(team, suffix, error):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    text = f"Nome,Email,Horas por dia de trabalho{suffix}\nAna,ana@example.invalid,7,5\n"
    preview = send(admin, text)
    saved = confirm(admin, text)
    with app.app_context():
        assert User.query.filter_by(email="ana@example.invalid").count() == 0
    for response in (preview, saved):
        assert response.status_code == 400
        assert error in response.text
    assert confirm(admin, text.replace("7,5", '"7,5"')).status_code == 302
    with app.app_context():
        assert User.query.filter_by(email="ana@example.invalid").one().daily_minutes == 450


def test_names_are_text_and_not_markup_or_formulas(team):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    text = "Nome;Email\n<b>Eva</b>;eva@example.invalid\n"
    assert "&lt;b&gt;Eva" in send(admin, text).text and "<b>Eva" not in send(admin, text).text
    template = admin.get("/admin/utilizadores/importar/modelo").text
    assert ";'+351 912 345 678;" in template and ";+351 912 345 678;" not in template
    assert confirm(admin, template).status_code == 302
    with app.app_context():
        ana = User.query.filter_by(email="ana@example.com").one()
        assert ana.record.phone == "+351 912 345 678"


def test_import_matches_managers_once_without_loading_whole_accounts(team, monkeypatch):  # noqa: F811
    from sqlalchemy import event

    from app.services import accounts

    app, ids = team
    rows = [["Nome", "Email", "Responde a"]]
    rows.extend([f"Pessoa {i}", f"p{i}@example.invalid", "Worker" if i % 2 else "worker@example.invalid"] for i in range(24))
    rows.extend([["João", "a@example.invalid", ""], ["Joao", "b@example.invalid", ""],
                 ["Ana", "ana@example.invalid", "João"], ["Rui", "rui@example.invalid", "b@example.invalid"]])
    normalise = accounts.search_key
    calls, reads = [], []

    def counted(value):
        calls.append(1)
        return normalise(value)

    def observe(_conn, _cursor, statement, *_args):
        if statement.startswith("SELECT") and "FROM user " in " ".join(statement.replace('"', "").split()) + " ":
            reads.append(statement)

    monkeypatch.setattr(accounts, "search_key", counted)
    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", observe)
        try:
            items = accounts.read_import(rows)
            assert "Há mais de uma pessoa" in items[-2]["problems"][0]
            assert accounts.save_import(items) == 27
            db.session.commit()
        finally:
            event.remove(db.engine, "before_cursor_execute", observe)
        assert StaffRecord.query.filter_by(manager_id=ids["worker"]).count() == 25  # Including Mate.
        assert User.query.filter_by(name="Rui").one().record.manager.email == "b@example.invalid"
    assert len(reads) == 1
    assert len(calls) <= 3 * len(rows)
    assert "password_hash" not in reads[0]


def test_manager_cycles_distinguish_members_from_their_reports(team):  # noqa: F811
    from app.services import accounts

    app, _ids = team
    rows = [["Nome", "Email", "Responde a"]]
    for person, manager in (("Ana", "Bia"), ("Bia", "Caio"), ("Caio", "Diogo"), ("Diogo", "Bia"),
                            ("Eva", "Ana"), ("Filipe", "Worker"), ("Graça", "Filipe")):
        rows.append([person, f"p{len(rows)}@example.invalid", manager])
    with app.app_context():
        for data in (rows[1:], rows[:0:-1]):
            items = accounts.read_import([rows[0], *data])
            problems = {item["name"]: item["problems"] for item in items}
            for member in ("Bia", "Caio", "Diogo"):
                assert problems[member] == ["Esta pessoa acabaria por responder a si própria."]
            for report in ("Ana", "Eva"):
                assert problems[report] == ["A linha de quem esta pessoa responde tem um problema."]
            assert not problems["Filipe"] and not problems["Graça"]


def test_a_long_invalid_reporting_chain_is_checked_once():
    from app.services import accounts

    class Row(dict):
        reads = 0

        def __getitem__(self, key):
            if key == "manager_email":
                Row.reads += 1
            return super().__getitem__(key)

    items = [Row(name=f"Person {n}", email=f"p{n}@example.invalid", manager=f"p{n + 1}@example.invalid",
                 manager_email=None, existing=None, problems=[]) for n in range(60)]
    accounts._find_managers(items, {}, {item["email"]: item for item in items})
    assert all(len(item["problems"]) == 1 for item in items)
    assert Row.reads <= 2 * len(items)


def test_the_same_file_confirmed_twice_at_once_creates_each_account_once(concurrent):  # noqa: F811
    app, _ids = concurrent
    clients = [login(app, "admin") for _ in range(3)]
    statuses = together([lambda client=client: confirm(client) for client in clients])
    assert statuses.count(302) >= 1 and set(statuses) <= {200, 302, 409}
    with app.app_context():
        assert User.query.filter(User.password_hash == "").count() == 2 and StaffRecord.query.count() == 2

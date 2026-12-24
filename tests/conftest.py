import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    # Tests must not inherit real database or administrator settings.
    for name in ("DATABASE_HOST", "DATABASE_USER", "DATABASE_PASSWORD", "DATABASE_NAME", "DATABASE_URL", "ADMIN_EMAIL", "ADMIN_PASSWORD", "ADMIN_NAME", "SECRET_KEY", "FLASK_DEBUG"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def database_url(tmp_path):
    """Use a temporary SQLite file or an isolated schema in a PostgreSQL test database."""
    test_url = os.environ.get("TEST_DATABASE_URL")
    if not test_url:
        yield f"sqlite:///{tmp_path / 'test.db'}"
        return

    url = make_url(test_url)
    if url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must point to a dedicated PostgreSQL test database.")
    url = url.set(drivername="postgresql+psycopg")
    engine = create_engine(url)
    schema = f"bs_manager_test_{uuid4().hex}"
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
    # A test that blocks its own database fails after a minute instead of waiting for ever.
    options = f"{url.query.get('options', '')} -csearch_path={schema} -clock_timeout=60s".strip()
    try:
        yield url.update_query_dict({"options": options}).render_as_string(hide_password=False)
    finally:
        # Drop only the random schema created above; never reset the database.
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        engine.dispose()


def add_project(name, *people, **values):
    """A project with these people, added to the current session. Users or their ids."""
    from app import db
    from app.models import Project, User
    from app.models.customers import search_key

    project = Project.query.filter_by(name_key=search_key(name)).first() or Project(name=name)
    for key, value in values.items():
        setattr(project, key, value)
    project.members = [*project.members, *(person for person in (item if isinstance(item, User) else db.session.get(User, item) for item in people) if person not in project.members)]
    db.session.add(project)
    db.session.flush()
    return project

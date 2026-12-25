from sqlalchemy import create_engine, pool
from sqlalchemy.engine import make_url

from alembic import context
from app.core.config import get_settings
from app.models import Base

url = make_url(get_settings().database_url).set(drivername="postgresql+psycopg")

if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()

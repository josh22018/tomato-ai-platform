from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from shared.config import settings

# A fixed pool. By default SQLAlchemy keeps 5 connections and closes any extra one after a single use,
# so a busy gateway would reconnect all the time. Four services x 20 stays below Postgres's limit of 100.
# pool_pre_ping replaces connections that died, for example after a Postgres restart.
engine = create_async_engine(settings.database_url, pool_size=20, max_overflow=0, pool_pre_ping=True)
open_session = async_sessionmaker(engine, expire_on_commit=False)

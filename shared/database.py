from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from shared.config import settings

# pool_pre_ping replaces connections that died, for example after a Postgres restart.
engine = create_async_engine(settings.database_url, pool_pre_ping=True)
open_session = async_sessionmaker(engine, expire_on_commit=False)

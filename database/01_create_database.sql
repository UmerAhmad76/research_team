-- =====================================================================
-- STEP 1 of 3 :: run while connected to the default "postgres" database
-- pgAdmin: Servers > PostgreSQL > Databases > "postgres" > Query Tool
-- Run each statement separately (CREATE DATABASE cannot run inside a
-- transaction block, so use "Execute script" one statement at a time).
-- =====================================================================

-- Application role: least-privilege login used by the FastAPI backend.
-- CHANGE THE PASSWORD before running, and put the same one in .env.
CREATE ROLE research_app WITH LOGIN PASSWORD 'change_this_password';

-- Dedicated database owned by the app role.
CREATE DATABASE research_team
    WITH OWNER = research_app
         ENCODING = 'UTF8'
         TEMPLATE = template0;
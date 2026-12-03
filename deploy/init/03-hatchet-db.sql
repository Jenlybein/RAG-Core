-- Hatchet 任务调度引擎需要独立数据库（与 rag_db、langfuse 分开）
SELECT 'CREATE DATABASE hatchet'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'hatchet')\gexec

-- 仅在回退事务持有排他锁时检查存量数据，避免误删已选模型。
LOCK TABLE conversations, tasks IN ACCESS EXCLUSIVE MODE;
ALTER TABLE conversations NO FORCE ROW LEVEL SECURITY;
ALTER TABLE tasks NO FORCE ROW LEVEL SECURITY;
DO $guard$
BEGIN
    IF EXISTS (SELECT FROM conversations WHERE model_id <> 'default')
       OR EXISTS (SELECT FROM tasks WHERE model_id <> 'default' OR phase IN ('running','waiting_input'))
    THEN
        RAISE EXCEPTION 'Refusing to drop nonempty table fields or active tasks';
    END IF;
END
$guard$;
ALTER TABLE tasks FORCE ROW LEVEL SECURITY;
ALTER TABLE conversations FORCE ROW LEVEL SECURITY;
DROP INDEX requests_by_input;
ALTER TABLE tasks DROP COLUMN model_id;
ALTER TABLE conversations DROP COLUMN model_id;

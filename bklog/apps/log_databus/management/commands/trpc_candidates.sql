-- 在 APM 库只读执行。只输出迁移所需的四个 ID，不导出应用名、服务名或日志。
SELECT DISTINCT d.bk_biz_id, d.collector_config_id, d.index_set_id, d.bk_data_id
FROM apm_logdatasource AS d
WHERE d.collector_config_id > 0 AND d.index_set_id > 0 AND d.bk_data_id > 0
  AND EXISTS (
    SELECT 1 FROM apm_toponode AS t
    -- 同一个 system 元素必须同时满足名称和框架证据，避免跨元素拼接误标。
    JOIN JSON_TABLE(t.`system`, '$[*]' COLUMNS (
        framework VARCHAR(64) PATH '$.name',
        rpc_system VARCHAR(128) PATH '$.extra_data.rpc_system',
        trpc_ns VARCHAR(1024) PATH '$.extra_data."attributes.trpc.namespace"'
    )) AS f ON TRUE
    WHERE t.bk_biz_id = d.bk_biz_id AND t.app_name = d.app_name
      AND JSON_UNQUOTE(JSON_EXTRACT(t.extra_data, '$.kind')) = 'service'
      AND f.framework = 'trpc'
      AND (LOWER(TRIM(f.rpc_system)) = 'trpc' OR NULLIF(TRIM(f.trpc_ns), '') IS NOT NULL)
  )
ORDER BY d.bk_biz_id, d.collector_config_id;

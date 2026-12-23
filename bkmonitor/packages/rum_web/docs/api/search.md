# RUM 检索接口协议

## 1 公共约定与数据结构

### 1.1 Filter

过滤条件，用于 `list_records`、`get_fields_option_values`、`generate_query_string` 等接口的 `filters` 参数。

| 参数名称     | 类型     | 必填 | 描述                     |
|----------|--------|----|------------------------|
| key      | String | 是  | 查询键                    |
| operator | String | 是  | 操作符                    |
| value    | Array  | 是  | 查询值列表，支持字符串、数值和布尔值  |
| options  | Object | 否  | 操作符选项，见 Filter.options |

- Filter.options

| 参数名称           | 类型      | 必填 | 描述                            |
|----------------|---------|----|-------------------------------|
| is_wildcard    | Boolean | 否  | 是否使用通配符，默认 `false`            |
| group_relation | String  | 否  | 分组关系，枚举值：`AND` / `OR`，默认 `OR` |

`virtual.*` 字段只支持 `equal`、`not_equal`，取值直接传列表或分析接口返回的字符串；`--` 是缺失成员占位符，前端无需拆分。具体可用操作符以 `view_config.fields[].supported_operations` 为准。

#### 全文检索

Span、View 和 Session 均支持在 `filters` 中传入 `key: "*"`。该键由检索接口识别，无需在 `view_config.fields` 中查找。

- `operator` 使用 `like`，兼容 UI 选择器的 `include`。`value` 至少提供一项，每项均不能为空或纯空白。请传原文，后端统一转义反斜杠和双引号。
- 每个值按无字段短语检索。匹配范围取决于索引和分词配置，`keyword` 字段通常需要完整值。不会自动补充首尾通配符，不支持 `is_wildcard: true`。
- 同一条件的多个值按 `options.group_relation` 组合，默认 `OR`，可指定 `AND`。不同全文条件、普通字段过滤与已有的 `query_string` 之间取交集。

例如，`{"key":"*","operator":"like","value":["alpha","beta"]}` 对应 `("alpha" OR "beta")`。普通字段仍按结构化条件过滤。

### 1.2 Hover

核心关键字段、加载阶段、里程碑、Web Vitals 和评级使用统一的 Hover 结构：

```json
{
  "hover": {
    "title": "LCP（最大内容绘制）",
    "description": "从开始打开页面到视口内最大内容元素（图片、视频封面或文本块）完成渲染的耗时。",
    "user_experience": "页面主要内容呈现完毕的时刻，用户由此判断页面已基本可用。",
    "source": {
      "label": "web.dev · Largest Contentful Paint",
      "url": "https://web.dev/articles/lcp"
    }
  }
}
```

| 参数名称 | 类型 | 必填 | 描述 |
| --- | --- | --- | --- |
| title | String | 是 | Hover 标题 |
| description | String | 是 | 专业解释，不包含计算方式、公式或原始字段表达式 |
| user_experience | String | 否 | 用户可感知的页面表现 |
| source | Object | 否 | 参考来源 |
| source.label | String | source 存在时必填 | 来源名称 |
| source.url | String | source 存在时必填 | 官方定义或规范链接 |

`hover` 是可选字段，当前可能出现在以下位置：

| 展示对象 | 字段路径 |
| --- | --- |
| 核心字段表头与详情标签 | `view_config.fields[].extra_config.hover` |
| Resource、View 加载阶段 | `sections.loading_timing.data.groups[].phases[].hover` |
| View 指标标记 | `sections.loading_timing.data.markers[].hover` |
| View 累计里程碑 | `sections.loading_timing.data.milestones[].hover` |
| View Web Vital | `sections.web_vitals.data.<metric>.hover` |
| Vital 详情 | `sections.vital_rating.data.hover` |
| Web Vital 评级 | 上述对象内 `display.rating_config[].hover` |

消费端仅在字段存在时为对应展示项增加虚线标识，并在 Hover 时展示内容；字段缺失时不展示虚线。

### 1.3 调用约定

先按 `mode` 获取 `view_config`，再查询列表或字段分析。详情使用对应记录 ID，时间线使用 Session ID 或 View ID。

- 请求中的 `start_time`、`end_time` 为 Unix 秒级时间戳，响应中的时间与时长按 `field_unit` 解释（`us` 为微秒，`ms` 为毫秒）。
- `list_records` 返回扁平字段名（如 `attributes.session.id`），详情的 `origin_data` 保留原始嵌套结构。
- Session/View 字段分析以查询窗口内的开始事件为样本，列表可包含窗口前已开始、窗口内仍有活动的实体。
- View 字段分析使用创建时的字段值，加载耗时等后续产生的字段可能没有统计结果。

---

## 2 RUM 接口

### 2.1 list_records - 分页查询记录列表

POST /rum/search/list_records/

#### 2.1.1 Request

| 参数名称         | 类型            | 必填  | 描述                                                                  |
| ------------ | ------------- | --- | ------------------------------------------------------------------- |
| bk_biz_id    | Integer       | 是   | 业务 ID                                                               |
| app_name     | String        | 是   | 应用名称                                                                |
| mode         | String        | 否   | 查询层级模式，枚举值：<br/>- `span`<br/>- `view`<br/>- `session`<br/>默认 `span` |
| start_time   | Integer       | 是   | 开始时间（Unix 秒级时间戳）                                                    |
| end_time     | Integer       | 是   | 结束时间（Unix 秒级时间戳）                                                    |
| offset       | Integer       | 否   | 分页偏移量，默认 0，最小 0                                                     |
| limit        | Integer       | 否   | 每页数量，默认 10，最小 1                                                     |
| sort         | Array[String] | 否   | 排序条件，字段名前加 `-` 表示降序，默认 `[]`，为空时使用 `view_config.default_sort`        |
| filters      | Array[Filter] | 否   | 过滤条件，见 [1.1 Filter](#11-filter)，默认 `[]`                             |
| query_string | String        | 否   | 查询字符串，默认 `""`                                                       |

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "query_string": "",
  "filters": [
    {
      "key": "attributes.span_type",
      "operator": "equal",
      "value": [
        "resource"
      ]
    }
  ],
  "start_time": 1785999805,
  "end_time": 1786003405,
  "offset": 0,
  "limit": 10,
  "sort": [
    "-start_time"
  ]
}
```

#### 2.1.2 Response

返回包含 `list` 的分页结果，不返回总条数。Session/View 每项对应一个 Session/View，计数和持续时长描述该实体，而非当前筛选条件下的事件数量。

```json
{
  "list": [
    {
      "span_id": "29926da51cae17cf",
      "trace_id": "206fa04fb665bf8ef1fba9255b59c3e1",
      "span_name": "browser.resource",
      "start_time": 1785999805554800,
      "end_time": 1785999806588300,
      "elapsed_time": 1033500,
      "attributes.span_type": "resource",
      "status.code": 0
    }
  ]
}
```

列表始终返回扁平字段值，复合列不改变返回类型。例如：

```json
{
  "span_name": "POST /api/orders",
  "attributes.resource.size": 1024,
  "attributes.resource.delivery_type": "cache",
  "virtual.browser": "Chrome 131",
  "resource.user_agent.os.name": "macOS",
  "virtual.network": "-- / 4g"
}
```

前端按 `view_config.fields[].extra_config.composite` 组装单元格。展示取值见 [2.2.3 复合字段展示取值](#223-复合字段展示取值)。虚拟字段由后端计算，过滤、分析和排序使用对应的 `virtual.*` 字段名。

Session 请求与响应节选：

```json
{"bk_biz_id": 2, "app_name": "rum-demo", "mode": "session", "start_time": 1785999805, "end_time": 1786003405, "limit": 10}
```

```json
{"list": [{"attributes.session.id": "sess-001", "start_time": 1785999805000000, "duration": 300000000, "view_count": 2}]}
```

View 请求与响应节选：

```json
{"bk_biz_id": 2, "app_name": "rum-demo", "mode": "view", "start_time": 1785999805, "end_time": 1786003405, "limit": 10}
```

```json
{
  "list": [{
    "attributes.view.id": "view-001",
    "attributes.view.url_template": "/order",
    "start_time": 1785999805000000,
    "error_count": 0
  }]
}
```

`frustration_count` 表示异常点击数。包含 `rage_click`、`dead_click`、`error_click` 任一类型的 Action 计一次，同一 Action 命中多个类型也只计一次，无匹配记录时为 `0`。
`js_error_count` 表示 JS 异常数。统计 `attributes.error.source` 为 `window.error` 或 `unhandledrejection` 的 Error 记录数，无匹配记录时为 `0`。

### 2.2 view_config - 页面视图配置

GET /rum/search/view_config/?app_name=rum-demo&bk_biz_id=2

#### 2.2.1 Request

| 参数名称       | 类型      | 必填  | 描述                                                                  |
| ---------- | ------- | --- | ------------------------------------------------------------------- |
| bk_biz_id  | Integer | 是   | 业务 ID                                                               |
| app_name   | String  | 是   | 应用名称                                                                |
| mode       | String  | 否   | 查询层级模式，枚举值：<br/>- `span`<br/>- `view`<br/>- `session`<br/>默认 `span` |
| start_time | Integer | 否   | 开始时间（Unix 秒级时间戳）；不传时由查询层基于数据保留期自动补齐                                 |
| end_time   | Integer | 否   | 结束时间（Unix 秒级时间戳）；不传时由查询层基于数据保留期自动补齐                                 |

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "start_time": 1785999805,
  "end_time": 1786003405
}
```

#### 2.2.2 Response

`extra_config` 仅返回 `composite` 和 `hover`，`virtual` 配置不返回前端。

顶层结构：

| 参数名称                     | 类型            | 描述                                                                      |
|--------------------------|---------------|-------------------------------------------------------------------------|
| default_sort             | Array[String] | 默认排序条件，字段名前加 `-` 表示降序                                                   |
| fields                   | Array[Field]  | 全量字段列表（包含所有分组及非分组字段）                                                    |
| groups                   | Array[Group]  | 分组列表，每个分组通过 `field_names` 引用 `fields` 中的字段                              |
| display_fields           | Array[String] | 列表页默认展示的字段名列表                                                           |
| resident_fields          | Array[String] | 常驻筛选字段名列表，前端置顶展示并默认带出这些筛选维度                                        |
| span_type_resident_fields | Object | 各 Span 类型的常驻筛选字段，仅 `mode=span` 返回 |
| span_type_display_fields | Object        | 各 Span 类型的默认展示字段，key 为 Span 类型，value 为字段名列表；前端切换类型时使用此配置（只在 span 视图下返回） |

- Field

| 参数名称                 | 类型                  | 描述                                                                                              |
| -------------------- | ------------------- | ----------------------------------------------------------------------------------------------- |
| field_name           | String              | 字段名                                                                                             |
| field_alias          | String              | 字段别名，无别名时与 `field_name` 相同                                                                      |
| field_type           | String              | 字段类型（如 `keyword`、`long`、`double` 等），虚拟字段为 `keyword`                                             |
| field_unit           | String              | 字段单位（可选，如 `us`、`ms`、`bytes`）                                                                    |
| field_display_type   | String              | 字段展示类型（可选），枚举值：<br/>- `datetime`（日期时间）<br/>- `duration`（持续时长）<br/>仅需特殊渲染的字段才返回此字段               |
| origin_field         | String              | 顶层字段名（如 `attributes.url.full` 对应 `attributes`，`virtual.viewport` 对应 `virtual`）                  |
| is_real              | Boolean             | 是否为真实字段（`true` 表示数据中实际存在的字段，`false` 表示计算/虚拟字段）                                                  |
| is_searchable        | Boolean             | 是否支持搜索                                                                                          |
| is_agg               | Boolean             | 是否支持字段分析。时间展示字段、记录 ID（含会话 ID、View ID）和 WebSocket 连接 ID 不作为分析维度。 |
| is_list              | Boolean             | 是否支持在列表中展示                                                                                      |
| supported_operations | Array[Operation]    | 支持的操作符列表                                                                                        |
| option_values        | Array[OptionValue]  | 预设枚举值列表（可选，分析/候选值显示 {alias}（{value}），列表只显示 {alias}）                                             |
| extra_config         | Object              | 可选扩展配置：`composite` 的结构见 CompositeConfig；`hover` 为核心关键字段说明（含枚举取值分行释义、缩写和特殊概念解释），结构见 [Hover](#12-hover) |
| rating_config        | Array[RatingConfig] | 字段评级配置（可选，如 Web Vitals 指标的好坏评定阈值）；每个元素含 `rating`（评级标识）与 `value`（该评级的阈值上限，可选，最大/最差评级可不传 `value`） |

- CompositeConfig

| 参数名称 | 类型 | 描述 |
| --- | --- | --- |
| primary | String | 默认排序和分析字段 |
| sections | Array[CompositeSection] | 按展示顺序排列的行 |

- CompositeSection

| 参数名称 | 类型 | 描述 |
| --- | --- | --- |
| items | Array[CompositeItem] | 正文成员 |
| badges | Array[CompositeItem] | 正文后的标签 |
| separator | String | 可选，仅连接正文成员 |

- CompositeItem

| 参数名称 | 类型 | 描述 |
| --- | --- | --- |
| field_name | String | 取 `record[field_name]`，复用该字段的元信息和查询能力 |
| type | String | 可选。正文成员取 `link` 时，可在新标签页打开有效的 HTTP(S) 地址。省略时按原有方式展示。 |
| show_if | Object | 可选，`{字段名: [候选值]}`，同字段取 OR，不同字段取 AND |

取值示例见 [2.2.3 复合字段展示取值](#223-复合字段展示取值)。

- Operation

| 参数名称        | 类型     | 描述  |
|-------------|--------|-----|
| operator    | String | 操作符 |
| label       | String | 标签  |
| placeholder | String | 占位符 |
| options | Array | 可选，操作符支持的选项，如通配符和多值关系 |

- OptionValue

| 参数名称  | 类型     | 描述                                |
|-------|--------|-----------------------------------|
| value | String / Number / Boolean | 枚举值                               |
| alias | String | 枚举别名，列表只展示别名，候选项与分析展示 `alias(value)` |

- RatingConfig

| 参数名称  | 类型     | 描述                                                                    |
|-------|--------|-----------------------------------------------------------------------|
| rating | String | 评级标识（如 `good` / `needs_improvement` / `poor`）                          |
| value  | Double | 该评级的阈值上限（可选，按阈值从小到大排列，最大/最差评级可不传 `value`）                      |

- Group

| 参数名称                 | 类型            | 描述                                                       |
|----------------------|---------------|----------------------------------------------------------|
| name[1]              | String        | 分组标识                                                     |
| alias                | String        | 分组别名                                                     |
| supported_span_types | Array[String] | 该分组适用的 Span 类型列表；前端切换类型时，若当前类型不在列表中则折叠该分组（只在 span 视图下返回） |
| field_names          | Array[String] | 该分组下的字段名列表，字段详情见顶层 `fields`                              |

[1]`name`: 分组标识

| 值              | 别名               |
|----------------|------------------|
| COMMON         | 公共字段             |
| APP_VERSION    | 应用 & 版本          |
| DEVICE_BROWSER | 终端 & 浏览器         |
| NETWORK_GEO    | 网络 & 地域          |
| USER           | 用户               |
| RESOURCE       | 资源加载             |
| WEBSOCKET      | WebSocket          |
| VIEW           | 视图               |
| ACTION         | 用户交互             |
| WEB_VITALS     | 网页指标（Web Vitals） |

响应节选（`fields`、`groups` 和各 Span 类型映射仅展示部分条目）：

```json
{
  "default_sort": ["-end_time"],
  "display_fields": ["span_name", "elapsed_time", "virtual.browser", "attributes.user.id", "end_time"],
  "resident_fields": [
    "attributes.session.id",
    "trace_id",
    "span_name",
    "resource.deployment.environment.name",
    "resource.user_agent.name",
    "attributes.view.url_template",
    "status.code",
    "attributes.user.id",
    "elapsed_time"
  ],
  "span_type_display_fields": {
    "resource": [
      "span_name",
      "elapsed_time",
      "attributes.resource.size",
      "attributes.view.url_template",
      "virtual.browser",
      "attributes.user.id",
      "end_time"
    ],
    "websocket": [
      "span_name",
      "attributes.websocket.phase",
      "attributes.websocket.connection.id",
      "attributes.view.url_template",
      "virtual.browser",
      "attributes.user.id",
      "start_time"
    ]
  },
  "span_type_resident_fields": {
    "resource": [
      "attributes.session.id",
      "attributes.url.template",
      "resource.deployment.environment.name",
      "resource.user_agent.name",
      "attributes.user.id",
      "attributes.http.request.method",
      "attributes.http.response.status_code",
      "elapsed_time"
    ],
    "websocket": [
      "span_name",
      "attributes.websocket.phase",
      "attributes.websocket.connection.id",
      "attributes.url.full",
      "attributes.view.url_template",
      "resource.user_agent.name",
      "resource.service.version",
      "attributes.user.id"
    ]
  },
  "fields": [
    {
      "field_name": "end_time",
      "field_alias": "结束时间",
      "field_type": "long",
      "field_unit": "us",
      "field_display_type": "datetime",
      "origin_field": "end_time",
      "is_real": true,
      "is_searchable": true,
      "is_agg": false,
      "is_list": true,
      "supported_operations": [
        {"operator": "equal", "label": "=", "placeholder": "请选择或直接输入，Enter分隔"},
        {"operator": "not_equal", "label": "!=", "placeholder": "请选择或直接输入，Enter分隔"},
        {"operator": "gt", "label": ">", "placeholder": "请选择或直接输入"},
        {"operator": "gte", "label": ">=", "placeholder": "请选择或直接输入"},
        {"operator": "lt", "label": "<", "placeholder": "请选择或直接输入"},
        {"operator": "lte", "label": "<=", "placeholder": "请选择或直接输入"},
        {"operator": "exists", "label": "存在", "placeholder": "确认字段已存在"},
        {"operator": "not exists", "label": "不存在", "placeholder": "确认字段不存在"}
      ]
    },
    {
      "field_name": "virtual.viewport",
      "field_alias": "视口",
      "field_type": "keyword",
      "origin_field": "virtual",
      "is_real": false,
      "is_searchable": true,
      "is_agg": true,
      "is_list": true,
      "supported_operations": [
        {"operator": "equal", "label": "=", "placeholder": "请选择或直接输入，Enter分隔"},
        {"operator": "not_equal", "label": "!=", "placeholder": "请选择或直接输入，Enter分隔"}
      ]
    }
  ],
  "groups": [
    {
      "name": "DEVICE_BROWSER",
      "alias": "终端 & 浏览器",
      "supported_span_types": ["view", "resource", "error", "vital", "long_task", "action", "websocket", "custom", "session"],
      "field_names": [
        "resource.device.type",
        "resource.user_agent.name",
        "resource.user_agent.version",
        "resource.user_agent.os.name",
        "virtual.browser",
        "virtual.viewport"
      ]
    }
  ]
}
```

Session 默认列（响应节选）：

```json
{
  "display_fields": [
    "attributes.session.id",
    "duration",
    "virtual.browser",
    "attributes.user.id",
    "start_time",
    "view_count",
    "action_count",
    "error_count"
  ]
}
```

View 默认列（响应节选）：

```json
{
  "display_fields": [
    "attributes.view.url_template",
    "duration",
    "web_vitals.lcp",
    "web_vitals.inp",
    "web_vitals.cls",
    "web_vitals.fcp",
    "web_vitals.ttfb",
    "virtual.browser",
    "attributes.user.id",
    "start_time"
  ]
}
```

#### 2.2.3 复合字段展示取值

**【必须遵循】当字段的 `extra_config.composite` 存在时，列表页面必须读取该配置，动态渲染复合字段。**

| Span 名称                                                                               | 页面                                                                            | 终端                                                                                  | 错误来源 / 位置                                                                         | ...                                                       |
| ------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- | ----------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- | --------------------------------------------------------- |
| <img src="assets/composite-span-name.png" width="300" alt="Span 名称按记录类型展示标签和第二行内容" /> | <img src="assets/composite-page.png" width="300" alt="页面路径、视口、加载类型与完整 URL" /> | <img src="assets/composite-environment.png" width="160" alt="浏览器与操作系统、网络质量分两行展示" /> | 第一行展示错误来源，第二行按需展示文件位置 | 复合字段需按 `extra_config.composite` 配置动态渲染，<br />后续会定义更多复合字段。 |

不展示空成员和空行，整列为空时显示 `--`。

**1）终端（Span / View / Session）**

`fields[]` 中的布局配置：

```json
{
  "field_name": "virtual.browser",
  "field_alias": "终端",
  "extra_config": {
    "composite": {
      "primary": "virtual.browser",
      "sections": [
        {"items": [{"field_name": "virtual.browser"}, {"field_name": "resource.user_agent.os.name"}], "separator": " · "},
        {"items": [{"field_name": "virtual.network"}]}
      ]
    }
  }
}
```

`record`：

```json
{
  "virtual.browser": "Chrome 130",
  "resource.user_agent.os.name": "macOS",
  "virtual.network": "wifi / 4g"
}
```

```text
第一行：Chrome 130 · macOS
--------------------------
第二行：wifi / 4g
```

**2）Span 名称**

`fields[]` 中的布局配置：

```json
{
  "field_name": "span_name",
  "extra_config": {
    "composite": {
      "primary": "span_name",
      "sections": [
        {
          "items": [{"field_name": "span_name"}],
          "badges": [
            {"field_name": "attributes.view.loading_type", "show_if": {"attributes.span_type": ["view"]}},
            {"field_name": "virtual.viewport", "show_if": {"attributes.span_type": ["view"]}},
            {"field_name": "attributes.resource.type", "show_if": {"attributes.span_type": ["resource"]}},
            {
              "field_name": "attributes.http.request.method",
              "show_if": {"attributes.span_type": ["resource"], "attributes.resource.type": ["xhr", "fetch"]}
            },
            {
              "field_name": "attributes.http.response.status_code",
              "show_if": {"attributes.span_type": ["resource"], "attributes.resource.type": ["xhr", "fetch", "iframe"]}
            },
            {"field_name": "attributes.long_task.entry_type", "show_if": {"attributes.span_type": ["long_task"]}},
            {"field_name": "attributes.action.type", "show_if": {"attributes.span_type": ["action"]}},
            {"field_name": "attributes.action.frustration.type", "show_if": {"attributes.span_type": ["action"]}},
            {"field_name": "events.attributes.exception.type", "show_if": {"attributes.span_type": ["error"]}}
          ]
        },
        {
          "items": [
            {"field_name": "attributes.action.target.selector", "show_if": {"attributes.span_type": ["action"]}},
            {"field_name": "status.message", "show_if": {"attributes.span_type": ["error"]}},
            {"field_name": "attributes.view.url", "type": "link", "show_if": {"attributes.span_type": ["view"]}},
            {"field_name": "attributes.url.full", "type": "link", "show_if": {"attributes.span_type": ["resource"]}},
            {"field_name": "attributes.url.full", "show_if": {"attributes.span_type": ["websocket"]}}
          ]
        }
      ]
    }
  }
}
```

第一行正文统一取 `span_name`，标签用方括号示意：

| 类型        | 取值字段 → 示例                                                                                                                                                                                                      | 列表展示                                                                                                                                                                                                                                     |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 全部        | 按每条记录的 `attributes.span_type` 匹配下列规则                                                                                                                                                                           | 混排各类型记录，沿用对应的两行展示                                                                                                                                                                                                                        |
| View      | `attributes.view.loading_type` → 初始加载<br />`virtual.viewport` → `1440 x 900`<br />`attributes.view.url` → `https://example.com/trace/home`                                                                                                                | <pre>第一行：/trace/home [初始加载] [1440 x 900]<br />--------------------------<br />第二行：https://example.com/trace/home</pre>                                                                                                                          |
| Resource  | `attributes.resource.type` → `xhr`、`iframe` 或 `js`<br />`attributes.http.request.method` → `POST`（仅 `xhr`、`fetch`）<br />`attributes.http.response.status_code` → `200`（仅 `xhr`、`fetch`、`iframe` 上报时展示）<br />`attributes.url.full` → 资源 URL | xhr、fetch：<pre>第一行：/api/orders [xhr] [POST] [200]<br />--------------------------<br />第二行：https://example.com/api/orders</pre>iframe：<pre>第一行：GET /embed [iframe] [200]<br />--------------------------<br />第二行：https://example.com/embed</pre>静态资源：<pre>第一行：main.js [js]<br />--------------------------<br />第二行：https://example.com/main.js</pre> |
| Error     | `events.attributes.exception.type` → `TypeError`<br />`status.message` → `Network request failed` | <pre>第一行：Failed to fetch [TypeError]<br />--------------------------<br />第二行：Network request failed</pre> |
| Vital     | 无标签                                                                                                                                                                                                            | <pre>第一行：INP</pre>                                                                                                                                                                                                                       |
| Long task | `attributes.long_task.entry_type` → 长动画帧                                                                                                                                                                       | <pre>第一行：long-animation-frame [长动画帧]</pre>                                                                                                                                                                                               |
| Action    | `attributes.action.type` → `click`<br />`attributes.action.frustration.type` → 无响应点击<br />`attributes.action.target.selector` → `button.submit`                                                                | <pre>第一行：提交 [click] [无响应点击]<br />--------------------------<br />第二行：button.submit</pre>                                                                                                                                                 |
| WebSocket | `attributes.url.full` → `wss://example.com/stream`（纯文本） | <pre>第一行：websocket.close<br />--------------------------<br />第二行：wss://example.com/stream</pre> |

**3）页面（Span / View）**

`fields[]` 中的布局配置：

```json
{
  "field_name": "attributes.view.url_template",
  "extra_config": {
    "composite": {
      "primary": "attributes.view.url_template",
      "sections": [
        {
          "items": [{"field_name": "attributes.view.url_template"}],
          "badges": [{"field_name": "attributes.view.loading_type"}, {"field_name": "virtual.viewport"}]
        },
        {"items": [{"field_name": "attributes.view.url", "type": "link"}]}
      ]
    }
  }
}
```

| 取值字段 → 示例 | 列表展示 |
| --- | --- |
| `attributes.view.url_template` → `/trace/home`<br />`attributes.view.loading_type` → 路由切换<br />`virtual.viewport` → `1440 x 900`<br />`attributes.view.url` → `https://example.com/trace/home` | <pre>第一行：/trace/home [路由切换] [1440 x 900]<br />--------------------------<br />第二行：https://example.com/trace/home</pre> |

**4）错误来源 / 位置**

`fields[]` 中的布局配置：

```json
{
  "field_name": "attributes.error.source",
  "extra_config": {
    "composite": {
      "primary": "attributes.error.source",
      "sections": [
        {"items": [{"field_name": "attributes.error.source"}]},
        {
          "items": [
            {"field_name": "attributes.code.filepath"},
            {"field_name": "attributes.code.lineno"},
            {"field_name": "attributes.code.column"}
          ],
          "separator": ":"
        }
      ]
    }
  }
}
```

`record`：

```json
{
  "attributes.code.filepath": "event-view.js",
  "attributes.code.lineno": 90,
  "attributes.code.column": 12,
  "attributes.error.source": "window.error"
}
```

```text
第一行：未捕获的 JS 异常
--------------------------
第二行：event-view.js:90:12
```

来源按 `option_values` 展示别名，缺少文件位置时只展示来源。

| record | 列表展示 |
| --- | --- |
| `{"attributes.error.source":"unhandledrejection"}` | 未处理的 Promise 异常 |
| `{}` | `--` |

**5）会话（Session）**

`fields[]` 中的布局配置：

```json
{
  "field_name": "attributes.session.id",
  "extra_config": {
    "composite": {
      "primary": "attributes.session.id",
      "sections": [
        {"items": [{"field_name": "attributes.session.id"}]},
        {
          "items": [{"field_name": "enter_url_template"}],
          "badges": [{"field_name": "virtual.viewport"}]
        }
      ]
    }
  }
}
```

`record`：

```json
{
  "attributes.session.id": "session-001",
  "enter_url_template": "/data-retrieval",
  "virtual.viewport": "1440 x 900"
}
```

```text
第一行：session-001
--------------------------
第二行：/data-retrieval [1440 x 900]
```

**6）连接阶段（WebSocket）**

`fields[]` 中的布局配置：

```json
{
  "field_name": "attributes.websocket.phase",
  "extra_config": {
    "composite": {
      "primary": "attributes.websocket.phase",
      "sections": [
        {"items": [{"field_name": "attributes.websocket.phase"}]},
        {
          "items": [
            {"field_name": "attributes.websocket.error.phase", "show_if": {"attributes.websocket.phase": ["error"]}},
            {"field_name": "attributes.websocket.close.code", "show_if": {"attributes.websocket.phase": ["close"]}}
          ]
        }
      ]
    }
  }
}
```

| 取值字段 → 示例 | 列表展示 |
| --- | --- |
| `attributes.websocket.phase` → `open` | <pre>第一行：连接成功</pre> |
| `attributes.websocket.phase` → `error`<br />`attributes.websocket.error.phase` → `connect` | <pre>第一行：发生错误<br />--------------------------<br />第二行：建立连接时</pre> |
| `attributes.websocket.phase` → `close`<br />`attributes.websocket.close.code` → `1000` | <pre>第一行：连接关闭<br />--------------------------<br />第二行：1000</pre> |

### 2.3 get_fields_option_values - 批量查询字段可选枚举值

POST /rum/search/get_fields_option_values/

#### 2.3.1 Request

| 参数名称         | 类型            | 必填 | 描述                                                                  |
|--------------|---------------|----|---------------------------------------------------------------------|
| bk_biz_id    | Integer       | 是  | 业务 ID                                                               |
| app_name     | String        | 是  | 应用名称                                                                |
| mode         | String        | 否  | 查询层级模式，枚举值：<br/>- `span`<br/>- `view`<br/>- `session`<br/>默认 `span` |
| start_time   | Integer       | 是  | 开始时间（Unix 秒级时间戳）                                                    |
| end_time     | Integer       | 是  | 结束时间（Unix 秒级时间戳）                                                    |
| fields       | Array[String] | 是  | 查询字段列表                                                              |
| limit        | Integer       | 否  | 每个字段返回的枚举值数量，默认 10，最小 1                                             |
| filters      | Array[Filter] | 否  | 过滤条件，见 [1.1 Filter](#11-filter)，默认 `[]`                                |
| query_string | String        | 否  | 查询字符串，默认 `""`                                                       |

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "query_string": "",
  "filters": [],
  "start_time": 1785999805,
  "end_time": 1786003405,
  "fields": [
    "attributes.span_type"
  ],
  "limit": 10
}
```

#### 2.3.2 Response

返回以字段名为 key、可选枚举值列表为 value 的字典。虚拟字段返回可直接用于过滤的字符串，例如 `"1440 x 900"`。

```json
{
  "attributes.span_type": [
    "resource",
    "view",
    "error",
    "action"
  ]
}
```

### 2.4 generate_query_string - 过滤条件转查询字符串

POST /rum/search/generate_query_string/

UI 模式切换到语句模式或复制查询语句时，将 `filters` 转成 `query_string`。全文条件按上述规则生成无字段短语，虚拟字段条件由后端展开为原始成员字段的查询表达式。

#### 2.4.1 Request

| 参数名称      | 类型            | 必填 | 描述                                                                  |
|-----------|---------------|----|---------------------------------------------------------------------|
| bk_biz_id | Integer       | 是  | 业务 ID                                                               |
| app_name  | String        | 是  | 应用名称                                                                |
| mode      | String        | 否  | 查询层级模式，枚举值：<br/>- `span`<br/>- `view`<br/>- `session`<br/>默认 `span` |
| filters   | Array[Filter] | 否  | 查询条件列表，默认 `[]`                                                      |

- Filter

见 [1.1 Filter](#11-filter)。

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "filters": [
    {
      "key": "attributes.span_type",
      "operator": "equal",
      "value": [
        "resource"
      ],
      "options": {
        "is_wildcard": false,
        "group_relation": "OR"
      }
    }
  ]
}
```

#### 2.4.2 Response

返回转换后的查询字符串（String）。

```json
"attributes.span_type: \"resource\""
```

### 2.5 fields_topk - 字段 Top-K

POST /rum/search/fields_topk/

#### 2.5.1 Request

| 参数名称         | 类型            | 必填 | 描述                                                                  |
|--------------|---------------|----|---------------------------------------------------------------------|
| bk_biz_id    | Integer       | 是  | 业务 ID                                                               |
| app_name     | String        | 是  | 应用名称                                                                |
| mode         | String        | 否  | 查询层级模式，枚举值：<br/>- `span`<br/>- `view`<br/>- `session`<br/>默认 `span` |
| start_time   | Integer       | 是  | 开始时间（Unix 秒级时间戳）                                                    |
| end_time     | Integer       | 是  | 结束时间（Unix 秒级时间戳）                                                    |
| fields       | Array[String] | 是  | 查询字段名称                                                              |
| limit        | Integer       | 否  | 返回数量限制，默认 5，最小 1                                                    |
| filters      | Array[Filter] | 否  | 过滤条件，默认 `[]`                                                        |
| query_string | String        | 否  | 查询字符串，默认 `""`                                                       |

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "query_string": "",
  "filters": [],
  "start_time": 1785999805,
  "end_time": 1786003405,
  "fields": [
    "kind"
  ],
  "limit": 5
}
```

#### 2.5.2 Response

返回字段 Top-K 统计列表，每个元素对应一个查询字段。虚拟字段按成员联合分组后合并计数，`value` 返回与列表一致的字符串。

| 参数名称           | 类型              | 描述        |
|----------------|-----------------|-----------|
| field          | String          | 字段名称      |
| distinct_count | Integer         | 该字段的去重值数量 |
| list           | Array[TopKItem] | Top-K 值列表 |

- TopKItem

| 参数名称        | 类型      | 描述              |
|-------------|---------|-----------------|
| value       | String  | 字段值             |
| count       | Integer | 该值出现的次数         |
| proportions | Float   | 该值占总数的百分比（不含 %） |

```json
[
  {
    "field": "kind",
    "distinct_count": 5,
    "list": [
      {
        "value": "1",
        "count": 4127148,
        "proportions": 88.504
      },
      {
        "value": "3",
        "count": 294804,
        "proportions": 6.321
      },
      {
        "value": "2",
        "count": 241082,
        "proportions": 5.169
      },
      {
        "value": "5",
        "count": 94,
        "proportions": 0.002
      },
      {
        "value": "4",
        "count": 93,
        "proportions": 0.001
      }
    ]
  }
]
```

### 2.6 field_statistics_info - 字段统计信息

POST /rum/search/field_statistics_info/

#### 2.6.1 Request

| 参数名称         | 类型            | 必填 | 描述                                                                  |
|--------------|---------------|----|---------------------------------------------------------------------|
| bk_biz_id    | Integer       | 是  | 业务 ID                                                               |
| app_name     | String        | 是  | 应用名称                                                                |
| mode         | String        | 否  | 查询层级模式，枚举值：<br/>- `span`<br/>- `view`<br/>- `session`<br/>默认 `span` |
| start_time   | Integer       | 是  | 开始时间（Unix 秒级时间戳）                                                    |
| end_time     | Integer       | 是  | 结束时间（Unix 秒级时间戳）                                                    |
| field        | Field         | 是  | 字段描述对象，见下表                                                          |
| filters      | Array[Filter] | 否  | 过滤条件，默认 `[]`                                                        |
| query_string | String        | 否  | 查询字符串，默认 `""`                                                       |

- Field

| 参数名称       | 类型     | 必填 | 描述   |
|------------|--------|----|------|
| field_name | String | 是  | 字段名称 |
| field_type | String | 是  | 字段类型 |

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "query_string": "",
  "filters": [],
  "start_time": 1785999917,
  "end_time": 1786003517,
  "field": {
    "field_name": "span_name",
    "field_type": "keyword"
  }
}
```

#### 2.6.2 Response

| 参数名称           | 类型      | 描述                                       |
|----------------|---------|------------------------------------------|
| total_count    | Integer | 查询时间范围内的记录总数                             |
| field_count    | Integer | 该字段有值的记录数                                |
| distinct_count | Integer | 该字段的去重值数量                                |
| field_percent  | Float   | 字段覆盖率（`field_count / total_count × 100`） |
| value_analysis | Object  | 数值类字段的统计分析，字符串类字段不返回此字段                  |

虚拟字段按 `keyword` 请求，返回覆盖率和去重统计，不返回 `value_analysis`。

- value_analysis（仅数值类字段返回）

| 参数名称   | 类型    | 描述  |
|--------|-------|-----|
| avg    | Float | 平均值 |
| min    | Float | 最小值 |
| max    | Float | 最大值 |
| median | Float | 中位数 |

- 字符串类

```json
{
  "distinct_count": 544,
  "field_count": 4647434,
  "total_count": 4647434,
  "field_percent": 100
}
```

- 数值类

```json
{
  "total_count": 1284935,
  "field_count": 1284935,
  "distinct_count": 4,
  "field_percent": 100,
  "value_analysis": {
    "avg": 1.097,
    "min": 1,
    "max": 4,
    "median": 1
  }
}
```

### 2.7 field_statistics_graph - 字段统计图表

POST /rum/search/field_statistics_graph/

#### 2.7.1 Request

| 参数名称         | 类型            | 必填 | 描述                                                                  |
|--------------|---------------|----|---------------------------------------------------------------------|
| bk_biz_id    | Integer       | 是  | 业务 ID                                                               |
| app_name     | String        | 是  | 应用名称                                                                |
| mode         | String        | 否  | 查询层级模式，枚举值：<br/>- `span`<br/>- `view`<br/>- `session`<br/>默认 `span` |
| start_time   | Integer       | 是  | 开始时间（Unix 秒级时间戳）                                                    |
| end_time     | Integer       | 是  | 结束时间（Unix 秒级时间戳）                                                    |
| field        | Field         | 是  | 字段描述对象，见下表                                                          |
| filters      | Array[Filter] | 否  | 过滤条件，默认 `[]`                                                        |
| query_string | String        | 否  | 查询字符串，默认 `""`                                                       |

- Field：非数值类型的 `values` 传 TopK 返回的 `list[*].value`，数值类型按 `[min_value, max_value, distinct_count, interval_num]` 传值。前三项取 `field_statistics_info` 的 `value_analysis.min`、`value_analysis.max`、`distinct_count`，最后一项为期望区间数。

| 参数名称       | 类型                    | 必填 | 描述                                                                       |
|------------|-----------------------|----|--------------------------------------------------------------------------|
| field_name | String                | 是  | 字段名称                                                                     |
| field_type | String                | 是  | 字段类型：`keyword`、`boolean`、`integer`、`long`、`float`、`double`                                           |
| values     | Array | 数值类型必填 | 数值类至少四项，顺序见上文<br/>非数值类传 TopK 的值 |

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "query_string": "",
  "filters": [],
  "start_time": 1785999917,
  "end_time": 1786003517,
  "field": {
    "field_name": "span_name",
    "field_type": "keyword",
    "values": [
      "build-metadata-query",
      "check-must-query-feature-flag",
      "query-ts-to-query-metric",
      "http-api-metadata",
      "jwt-auth"
    ]
  }
}
```

#### 2.7.2 Response

| 参数名称   | 类型            | 描述     |
|--------|---------------|--------|
| series | Array[Series] | 图表数据序列 |

- Series

| 参数名称                   | 类型           | 描述                        |
|------------------------|--------------|---------------------------|
| dimensions             | Object       | 维度键值对，key 为字段名，value 为维度值 |
| target                 | String       | 查询目标描述字符串                 |
| metric_field           | String       | 指标字段名                     |
| datapoints             | Array[Array] | 数据点列表，每个元素为 `[值, 毫秒时间戳]`  |
| alias                  | String       | 别名                        |
| stat                   | Object       | 统计信息                      |
| type                   | String       | 图表类型（如 `bar`）             |
| dimensions_translation | Object       | 维度翻译映射                    |
| unit                   | String       | 单位                        |

```json
{
  "series": [
    {
      "dimensions": {
        "span_name": "build-metadata-query"
      },
      "target": "count(span_name){span_name=build-metadata-query}",
      "metric_field": "_result_",
      "datapoints": [
        [
          3498,
          1785999840000
        ]
      ],
      "alias": "_result_",
      "stat": {},
      "type": "bar",
      "dimensions_translation": {},
      "unit": ""
    }
  ],
  "metrics": []
}
```

### 2.8 download_topk - 下载 Top-K 数据为 CSV

POST /rum/search/download_topk/

#### 2.8.1 Request

沿用 [fields_topk](#25-fields_topk---字段-top-k) 的参数，但 `fields` 必须且只能包含一个字段。

| 参数名称         | 类型            | 必填 | 描述                                                                  |
|--------------|---------------|----|---------------------------------------------------------------------|
| bk_biz_id    | Integer       | 是  | 业务 ID                                                               |
| app_name     | String        | 是  | 应用名称                                                                |
| mode         | String        | 否  | 查询层级模式，枚举值：<br/>- `span`<br/>- `view`<br/>- `session`<br/>默认 `span` |
| start_time   | Integer       | 是  | 开始时间（Unix 秒级时间戳）                                                    |
| end_time     | Integer       | 是  | 结束时间（Unix 秒级时间戳）                                                    |
| fields       | Array[String] | 是  | 查询字段名称                                                              |
| limit        | Integer       | 否  | 返回数量限制，默认 5，最小 1                                                    |
| filters      | Array[Filter] | 否  | 过滤条件，默认 `[]`                                                        |
| query_string | String        | 否  | 查询字符串，默认 `""`                                                       |

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "query_string": "",
  "filters": [],
  "start_time": 1785999805,
  "end_time": 1786003405,
  "fields": [
    "kind"
  ],
  "limit": 5
}
```

#### 2.8.2 Response

返回 CSV 格式的二进制文件内容（`bytes`），响应头 `Content-Type: text/csv`，文件名格式为
`topk_{bk_biz_id}_{app_name}_{field}.csv`。

CSV 列结构（无表头行）：

| 列序号   | 描述                 |
|-------|--------------------| 
| 第 1 列 | 字段值（value）         |
| 第 2 列 | 出现次数（count）        |
| 第 3 列 | 占比百分比（如 `88.504%`） |

---

### 2.9 list_application - 应用列表

POST /rum/meta/application/list_application/

#### 2.9.1 Request

| 参数名称        | 类型      | 必填 | 描述                                            |
|-------------|---------|----|-----------------------------------------------|
| bk_biz_id   | Integer | 是  | 业务 ID                                         |
| keyword     | String  | 否  | 关键词搜索，匹配 `app_name`、`app_alias`、`description` |
| filter_dict | Object  | 否  | 精确过滤字典                                        |
| sort        | String  | 否  | 排序条件，字段名前加 `-` 表示降序                           |

```json
{
  "bk_biz_id": 2
}
```

#### 2.9.2 Response

返回分页结构，`data` 字段包含应用列表。列表按数据状态排序：有数据（`normal`）的应用优先，其次按 `app_name` 字母序升序。

- Application

| 参数名称                   | 类型      | 描述                                                                       |
|------------------------|---------|--------------------------------------------------------------------------|
| application_id         | Integer | 应用 ID                                                                    |
| bk_biz_id              | Integer | 业务 ID                                                                    |
| app_name               | String  | 应用名称                                                                     |
| app_alias              | String  | 应用别名                                                                     |
| description            | String  | 应用描述                                                                     |
| client_type            | String  | 前端类型（如 `web`）                                                            |
| is_enabled             | Boolean | 是否启用                                                                     |
| data_status            | String  | 数据状态，枚举值：`normal`（有数据）/ `no_data`（无数据）/ `disabled`（已停用）                  |
| span_result_table_id   | String  | 原始日志结果表 ID                                                               |
| metric_result_table_id | String  | 聚合指标结果表 ID                                                               |
| is_create_finished     | Boolean | 应用是否创建完成（`span_result_table_id` 与 `metric_result_table_id` 均非空时为 `true`） |
| create_time            | String  | 创建时间                                                                     |
| update_time            | String  | 更新时间                                                                     |
| create_user            | String  | 创建人                                                                      |
| update_user            | String  | 更新人                                                                      |
| permission             | Object  | 当前用户权限，见 Permission                                                      |

- Permission

| 参数名称                      | 类型      | 描述        |
|---------------------------|---------|-----------|
| manage_rum_application_v2 | Boolean | 是否有管理应用权限 |
| view_rum_application_v2   | Boolean | 是否有查看应用权限 |

```json
{
  "total": 2,
  "columns": [],
  "data": [
    {
      "application_id": 46,
      "bk_biz_id": 2,
      "app_name": "aegisv2-demo",
      "app_alias": "aegisv2-demo",
      "description": "aegisv2-demo",
      "client_type": "web",
      "is_enabled": true,
      "data_status": "no_data",
      "span_result_table_id": "2_bkrum.rum_aegisv2_demo",
      "metric_result_table_id": "2_bkrum_metric_aegisv2_demo.__default__",
      "is_create_finished": true,
      "create_time": "2026-06-23 16:47:47+0800",
      "update_time": "2026-07-21 15:02:11+0800",
      "create_user": "admin",
      "update_user": "admin",
      "permission": {
        "manage_rum_application_v2": true,
        "view_rum_application_v2": true
      }
    }
  ]
}
```

### 2.10 statistics - 数据统计

POST /rum/search/statistics/

#### 2.10.1 Request

| 字段         | 类型          | 必选 | 描述                                                                                                                             |
|--------------|---------------|------|----------------------------------------------------------------------------------------------------------------------------------|
| bk_biz_id    | int           | 是   | 业务 ID                                                                                                                          |
| app_name     | string        | 是   | 应用名称                                                                                                                         |
| mode | String | 否 | 查询层级模式，可选 `span`、`view`、`session`，默认 `span` |
| group_name   | string        | 是   | 计算组，可选 `origin`（原始字段）。                                                                                              |
| cal_type     | string        | 是   | 指标计算类型，可选 `count`（计数）、`sum`（求和）、`distinct`（去重计数）、`max`（最大值）、`min`（最小值）、`avg`（平均值）、`cp50`（中位数）     |
| field        | string         | 是   | 计算字段，例如 `attributes.user.id`。                                                                                            |
| start_time   | int           | 否   | 开始时间（Unix 时间戳，秒）                                                                                                      |
| end_time     | int           | 否   | 结束时间（Unix 时间戳，秒）                                                                                                      |
| baseline     | string        | 否   | 对比基准时间偏移，默认 `0s`，表示当前查询窗口                                                                                        |
| time_shifts  | List[string]  | 否   | 时间偏移列表，支持 `1h`（1 小时前）、`1d`（1 天前）、`1w`（1 周前）、`1M`（一月前）等格式，最多支持 2 个对比时间点 |
| filters      | Array[Filter] | 否   | 过滤条件，见 [1.1 Filter](#11-filter)，默认 `[]`                                                                                    |
| query_string | String        | 否   | 查询字符串，默认 `""`                                                                                                            |
| group_by     | List[string]  | 否   | 分组字段；包含 `time` 时按 `interval` 分桶（`time` 为虚拟字段）                                                                                                       |
| interval | Integer | 否 | 分桶间隔（秒），正整数，仅在 `group_by` 含 `time` 时生效，缺省时按查询窗口自动计算 |

虚拟字段可作为 `group_by` 维度；作为计算字段 `field` 时仅支持 `count`、`distinct`。

例如，查询某个错误影响用户数，并返回相对前一个窗口的环比：

```json
{
    "bk_biz_id": 2,
    "app_name": "trpc-cluster-access-demo",
    "mode": "span",
    "group_name": "origin",
    "cal_type": "distinct",
    "field": "attributes.user.id",
    "baseline": "0s",
    "filters": [
      {"key": "attributes.code.lineno", "operator": "equal", "value": ["9"]},
      {"key": "attributes.code.column", "operator": "equal", "value": ["654249"]},
      {"key": "attributes.code.filepath", "operator": "equal", "value": ["https://example.com/static/js/app.js"]}
    ],
    "group_by": [],
    "time_shifts": ["0s", "1h"],
    "start_time": 1763535864,
    "end_time": 1763539464
}
```

#### 2.10.2 Response

| 参数名称 | 类型          | 描述                         |
|----------|---------------|------------------------------|
| total    | Integer       | 分组结果条数，不是指标计数值 |
| data     | Array[Record] | 分组统计结果列表             |

- Record

| 参数名称     | 类型          | 描述                                                                                                                             |
|--------------|---------------|----------------------------------------------------------------------------------------------------------------------------------|
| dimensions   | Object        | 分组维度，key 为 `group_by` 字段，未分组时为 `{}`，时间分桶的 `time` 为桶起点（Unix 秒级时间戳） |
| {time_shift} | Number / Null | 对应时间偏移的指标值，如 `0s`、`1h`，无数据时为 `null`                                                                           |
| growth_rates | Object        | `baseline` 相对各时间偏移的增长率，key 为时间偏移，value 为百分比数值（不含 %），无法计算时为 `null`                             |
| proportions  | Object        | 仅 `cal_type = count` 返回，key 为时间偏移，value 为该分组占同时间偏移总量的百分比（不含 %），总量为 0 或该分组无数据时为 `null` |

增长率为 `(基准值 − 对比值) / 对比值 × 100`，对比值为 `0` 时，基准值也为 `0` 返回 `0`，否则返回 `100`。

```json
{
  "total": 1,
  "data": [
    {
      "dimensions": {},
      "0s": 120,
      "1h": 100,
      "growth_rates": {
        "0s": 0,
        "1h": 20
      }
    }
  ]
}
```

### 2.11 record_detail - 记录详情

POST /rum/search/record_detail/

#### 2.11.1 Request

| 参数名称 | 类型 | 必填 | 描述 |
|----------|------|------|------|
| bk_biz_id | Integer | 是 | 业务 ID |
| app_name | String | 是 | 应用名称 |
| mode | String | 否 | 查询层级，可选 `span`、`view`、`session`，默认 `span` |
| record_id | String | 是 | `mode=span` 取 `span_id`，`mode=view` 取 `attributes.view.id`，`mode=session` 取 `attributes.session.id` |

```json
{"bk_biz_id": 2, "app_name": "rum-demo", "mode": "span", "record_id": "7d2f09b6f8bc31aa"}
```

```json
{"bk_biz_id": 2, "app_name": "rum-demo", "mode": "view", "record_id": "view-001"}
```

```json
{"bk_biz_id": 2, "app_name": "rum-demo", "mode": "session", "record_id": "sess-001"}
```

#### 2.11.2 Response

| 参数名称        | 类型             | 描述                    |
| ----------- | -------------- | --------------------- |
| origin_data | Object         | 记录原始数据，保留嵌套结构           |
| span_id     | String         | 详情对应的 Span ID         |
| overview    | Object         | 标题、徽标和公共信息，见 Overview |
| sections    | Array[Section] | 按展示顺序排列的详情区块          |

**Overview：**

| 参数名称   | 类型          | 描述                                 |
| ------ | ----------- | ---------------------------------- |
| title  | String      | 详情标题                               |
| badges | Array[Item] | 标题旁的关键指标与状态，省略 `value` 为 `null` 的项 |
| items  | Array[Item] | 应用、服务、页面、终端、用户、时间和环境               |

**Item：**

| 参数名称        | 类型     | 描述                                 |
| ----------- | ------ | ---------------------------------- |
| field_name  | String | 字段标识 *[1]*                         |
| value       | Any    | 原始值或计算值                            |
| field_alias | String | 可选，字段展示名称                          |
| alias       | String | 可选，枚举别名或展示文本，带单位的数值改用 `field_unit` |
| field_unit  | String | 可选，值的单位，如 `us`、`ms`                |

- *[1] 原始字段从 `GET /rum/search/view_config/` 读取 `field_alias`、`option_values` 与 `extra_config.hover` 等元信息；`display.` 前缀的展示字段由接口直接返回 `field_alias` 及可选 `alias`、`field_unit`。*

**Section：**

| 参数名称  | 类型          | 描述                                                                                                        |
| ----- | ----------- | --------------------------------------------------------------------------------------------------------- |
| key   | String      | 区块标识                                                                                                      |
| type  | String      | 区块类型：<br/>- `summary_cards`（卡片）<br/>- `key_value_list`（键值列表）<br/>- `waterfall`（时序）<br/>- `rating_bar`（评级） |
| data  | Object      | 分组指标、时序或评级数据                                                                                              |
| items | Array[Item] | 平铺字段列表，与 `data` 二选一                                                                                       |

新增结构：

| 参数名称                                | 类型          | 描述                                                                        |
| ----------------------------------- | ----------- | ------------------------------------------------------------------------- |
| `sections[].items`                  | Array[Item] | `type=key_value_list` 时，以键值对展示当前 Span 的关键信息，如 Resource 的请求地址、Error 的错误位置。 |
| `sections[].data.resource_transfer` | Array[Item] | `loading_timing` 区块的可选字段，展示资源发起方式、获取方式、协议和大小。                             |

##### 1）Resource（XHR 和 Fetch）

```json
{
  "origin_data": {
    "span_id": "7d2f09b6f8bc31aa",
    "attributes": {"span_type": "resource"},
    "status": {"code": 0},
    "links": [],
    "events": [],
    "resource": {
      "service.name": "bk-service",
      "service.version": "1.2.0",
      "user_agent.name": "Edge",
      "user_agent.version": "120",
      "user_agent.os.name": "Windows"
    }
  },
  "span_id": "7d2f09b6f8bc31aa",
  "overview": {
    "title": "POST /api/orders",
    "badges": [
      {"field_name": "attributes.http.request.method", "value": "POST"},
      {"field_name": "attributes.http.response.status_code", "value": 200},
      {"field_name": "attributes.resource.type", "value": "fetch"},
      {"field_name": "elapsed_time", "value": 128000}
    ],
    "items": [
      {"field_name": "display.span_type", "field_alias": "类型", "alias": "Resource(fetch)", "value": "Resource(fetch)"},
      {"field_name": "app_name", "value": "rum-demo"},
      {"field_name": "display.service", "field_alias": "服务", "value": "bk-service@1.2.0"},
      {"field_name": "attributes.view.url_template", "value": "/order/submit"},
      {"field_name": "display.terminal", "field_alias": "终端", "value": "Edge 120 · Windows"},
      {"field_name": "start_time", "value": 1788451565200000},
      {"field_name": "end_time", "value": 1788451565328000},
      {"field_name": "attributes.user.id", "value": "user-001"},
      {"field_name": "resource.deployment.environment.name", "value": "prod"}
    ]
  },
  "sections": [
    {
      "key": "key_info_list",
      "type": "key_value_list",
      "items": [
        {"field_name": "attributes.url.full", "value": "https://example.com/api/orders"},
        {"field_name": "attributes.url.template", "value": "/api/orders"},
        {"field_name": "attributes.server.address", "value": "example.com"}
      ]
    },
    {
      "key": "key_info",
      "type": "summary_cards",
      "data": {
        "request": {
          "attributes.http.request.method": "POST",
          "attributes.url.template": "/api/orders",
          "attributes.url.full": "https://example.com/api/orders",
          "attributes.server.address": "example.com"
        },
        "duration": {"elapsed_time": 128000},
        "http_result": {"attributes.http.response.status_code": 200, "status.code": 0},
        "transfer": {
          "display.compression_ratio": 0.6295,
          "attributes.resource.transfer_size": 3260,
          "attributes.resource.encoded_body_size": 3120,
          "attributes.resource.decoded_body_size": 8420
        }
      }
    },
    {
      "key": "loading_timing",
      "type": "waterfall",
      "data": {
        "unit": "ms",
        "total_duration": 128,
        "resource_transfer": [
          {"field_name": "attributes.resource.initiator_type", "value": "fetch"},
          {"field_name": "attributes.resource.delivery_type", "value": "service_worker"},
          {"field_name": "attributes.resource.protocol", "value": "h2"},
          {"field_name": "attributes.resource.transfer_size", "value": 3260},
          {"field_name": "attributes.resource.encoded_body_size", "value": 3120},
          {"field_name": "attributes.resource.size", "value": 8420}
        ],
        "groups": [
          {
            "alias": "资源调度",
            "phases": [
              {"key": "redirect", "alias": "重定向", "start": 0, "duration": 10},
              {
                "key": "prepare",
                "alias": "发起前等待",
                "start": 10,
                "duration": 2,
                "hover": {
                  "title": "发起前等待",
                  "description": "浏览器在发起网络请求前处理重定向、缓存、Service Worker 或连接复用等准备工作。",
                  "user_experience": "浏览器正在确定资源来源和请求方式，尚未开始接收内容。",
                  "source": {
                    "label": "W3C · Resource Timing",
                    "url": "https://www.w3.org/TR/resource-timing/"
                  }
                }
              }
            ]
          },
          {
            "alias": "Request / Response",
            "phases": [
              {"key": "dns", "alias": "DNS 查询", "start": 15, "duration": 5},
              {"key": "connect", "alias": "连接建立", "start": 20, "duration": 8},
              {"key": "tls", "alias": "TLS 建连", "start": 28, "duration": 7},
              {"key": "first_byte", "alias": "等待首字节", "start": 35, "duration": 45},
              {"key": "download", "alias": "内容传输", "start": 80, "duration": 20}
            ]
          }
        ]
      }
    }
  ]
}
```

##### 2）Resource（其他资源）

```json
{
  "span_id": "8e301ac709bd42bb",
  "overview": {
    "title": "db.svg",
    "badges": [
      {"field_name": "elapsed_time", "value": 60300},
      {"field_name": "attributes.resource.type", "value": "image"},
      {"field_name": "attributes.http.response.status_code", "value": 200}
    ]
  },
  "sections": [
    {
      "key": "key_info_list",
      "type": "key_value_list",
      "items": [
        {"field_name": "attributes.url.full", "value": "https://example.com/static/img/db.svg"},
        {"field_name": "attributes.url.template", "value": "/static/img/db.svg"}
      ]
    },
    {
      "key": "key_info",
      "type": "summary_cards",
      "data": {
        "http_result": {"attributes.http.response.status_code": 200, "status.code": 0},
        "duration": {"elapsed_time": 60300},
        "transfer": {
          "display.compression_ratio": 0.689,
          "attributes.resource.transfer_size": 0,
          "attributes.resource.encoded_body_size": 280833,
          "attributes.resource.decoded_body_size": 903000
        },
        "delivery": {"attributes.resource.delivery_type": "cache", "display.resource.cache_hit": true},
        "blocking": {"attributes.resource.render_blocking_status": "non-blocking"}
      }
    },
    {
      "key": "resource_info",
      "type": "summary_cards",
      "items": [
        {"field_name": "attributes.resource.type", "value": "image"},
        {"field_name": "attributes.url.template", "value": "/static/img/db.svg"},
        {"field_name": "attributes.resource.protocol", "value": "h2"}
      ]
    },
    {
      "key": "loading_timing",
      "type": "waterfall"
    }
  ]
}
```

##### 3）Action

```json
{
  "span_id": "e121536e5ae785a0",
  "overview": {
    "title": "click .submit-btn",
    "badges": [
      {"field_name": "elapsed_time", "value": 432000},
      {"field_name": "attributes.action.type", "value": "click"},
      {"field_name": "attributes.action.frustration.type", "value": "dead_click"},
      {"field_name": "status.code", "value": 0}
    ]
  },
  "sections": [
    {
      "key": "key_info_list",
      "type": "key_value_list",
      "items": [
        {"field_name": "attributes.action.type", "value": "click"},
        {"field_name": "attributes.action.id", "value": "action-001"},
        {"field_name": "attributes.action.target.name", "value": "提交"},
        {"field_name": "attributes.action.target.tag", "value": "button"},
        {"field_name": "attributes.action.target.selector", "value": "button.submit-btn"},
        {"field_name": "attributes.action.end_reason", "value": "activity_end"}
      ]
    },
    {
      "key": "key_info",
      "type": "summary_cards",
      "data": {
        "interaction": {"attributes.action.type": "click"},
        "target": {"attributes.action.target.name": "提交", "attributes.action.target.tag": "button"}
      }
    }
  ]
}
```

##### 4）Long Task

```json
{
  "span_id": "c49ddfc2ac5214d7",
  "overview": {
    "title": "longTask",
    "badges": [
      {"field_name": "elapsed_time", "value": 123500}
    ]
  },
  "sections": [
    {
      "key": "key_info_list",
      "type": "key_value_list",
      "items": [
        {"field_name": "elapsed_time", "value": 123500},
        {"field_name": "attributes.long_task.blocking_duration", "value": 42.5},
        {"field_name": "attributes.long_task.entry_type", "value": "long-animation-frame"},
        {"field_name": "attributes.action.ids", "value": ["action-001", "action-002"]}
      ]
    },
    {
      "key": "key_info",
      "type": "summary_cards",
      "data": {
        "duration": {"elapsed_time": 123500, "attributes.long_task.blocking_duration": 42.5},
        "action": {"attributes.action.ids": ["action-001", "action-002"]},
        "attribution": {"attributes.long_task.entry_type": "long-animation-frame"}
      }
    }
  ]
}
```

##### 5）Error

```json
{
  "span_id": "9d199175096474e4",
  "overview": {
    "title": "TypeError: Cannot read properties of undefined (reading 'name')",
    "badges": [{"field_name": "events.attributes.exception.type", "value": "TypeError"}]
  },
  "sections": [
    {
      "key": "key_info_list",
      "type": "key_value_list",
      "items": [
        {"field_name": "attributes.error.source", "value": "window.error"},
        {
          "field_name": "display.error.location",
          "field_alias": "错误位置",
          "value": "https://example.com/static/js/app.js:9:654249"
        }
      ]
    },
    {
      "key": "key_info",
      "type": "summary_cards",
      "data": {
        "error_type": {"events.attributes.exception.type": "TypeError"},
        "source": {
          "attributes.code.filepath": "https://example.com/static/js/app.js",
          "attributes.code.lineno": 9,
          "attributes.code.column": 654249
        }
      }
    }
  ]
}
```

| `attributes.error.source` | `key_info_list.items[].field_name`                                                                                                                                     |
| ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| --                        | `display.error.location`                                                                                                                                               |
| `resource`                | `attributes.url.full`                                                                                                                                                  |
| `csp`                     | `attributes.csp.effective_directive`<br />`attributes.csp.blocked_uri`<br />`attributes.csp.disposition`                                                               |
| `blank_screen`            | `attributes.blank_screen.reason`<br />`attributes.blank_screen.empty_sample_count`<br />`attributes.blank_screen.valid_sample_count`<br />`attributes.blank_screen.id` |

##### 6）Vital

```json
{
  "span_id": "ea1ae6490e17fd9d",
  "overview": {
    "title": "LCP",
    "badges": [
      {"field_name": "attributes.vital.value", "value": 2840},
      {"field_name": "display.rating_level", "alias": "需改进", "value": "needs_improvement"}
    ]
  },
  "sections": [
    {
      "key": "vital_rating",
      "type": "rating_bar",
      "data": {
        "attributes.vital.metric": "lcp",
        "attributes.vital.value": 2840,
        "hover": {
          "title": "LCP（最大内容绘制）",
          "description": "从开始打开页面到视口内最大内容元素（图片、视频封面或文本块）完成渲染的耗时。",
          "user_experience": "页面主要内容呈现完毕的时刻，用户由此判断页面已基本可用。",
          "source": {
            "label": "web.dev · Largest Contentful Paint",
            "url": "https://web.dev/articles/lcp"
          }
        },
        "display.rating_config": [
          {
            "rating": "good",
            "value": 2500,
            "alias": "良好",
            "hover": {
              "title": "良好",
              "description": "指标处于推荐区间，通常代表用户体验良好。"
            }
          },
          {
            "rating": "needs_improvement",
            "value": 4000,
            "alias": "需改进",
            "hover": {
              "title": "需改进",
              "description": "指标处于中间区间，部分用户可能已经感受到性能问题。"
            }
          },
          {
            "rating": "poor",
            "alias": "差",
            "hover": {
              "title": "差",
              "description": "指标超出推荐区间，用户较可能感受到明显的性能问题。"
            }
          }
        ]
      }
    }
  ]
}
```

评级按 `display.rating_config` 的顺序匹配。

##### 7）View

```json
{
  "span_id": "34e3b6ff1943346c",
  "overview": {
    "title": "view-001",
    "badges": [
      {"field_name": "duration", "value": 60300000},
      {"field_name": "is_active", "value": false}
    ],
    "items": [
      {"field_name": "attributes.view.previous_url_template", "value": "/product/:id/"},
      {"field_name": "start_time", "value": 1788451565200000}
    ]
  },
  "sections": [
    {
      "key": "key_info_list",
      "type": "key_value_list",
      "items": [
        {"field_name": "attributes.view.url", "value": "https://example.com/order/submit"},
        {"field_name": "attributes.view.loading_type", "value": "initial_load"}
      ]
    },
    {
      "key": "key_info",
      "type": "summary_cards",
      "data": {
        "duration": {"duration": 60300000, "is_active": false},
        "loading": {
          "attributes.view.loading_time": 200,
          "attributes.view.loading_time_source": "auto",
          "attributes.view.loading_type": "initial_load",
          "attributes.view.first_byte": 101.7,
          "attributes.view.dom_content_loaded": 140,
          "attributes.view.load_event": 175
        }
      }
    },
    {
      "key": "web_vitals",
      "type": "summary_cards",
      "data": {
        "ttfb": {
          "attributes.vital.metric": "ttfb",
          "attributes.vital.value": 101.7,
          "hover": {
            "title": "TTFB（首字节时间）",
            "description": "从开始请求页面到浏览器收到服务器响应首字节的耗时，包含重定向、DNS 解析、建立连接和服务端处理时间。",
            "user_experience": "请求发出后等待服务器首次回应的时间，过慢时页面会一直停在空白等待状态。",
            "source": {
              "label": "web.dev · Time to First Byte",
              "url": "https://web.dev/articles/ttfb"
            }
          },
          "display.rating_config": [
            {"rating": "good", "value": 800, "alias": "良好"},
            {"rating": "needs_improvement", "value": 1800, "alias": "需改进"},
            {"rating": "poor", "alias": "差"}
          ]
        },
        "fcp": {
          "attributes.vital.metric": "fcp",
          "attributes.vital.value": 120,
          "display.rating_config": [
            {"rating": "good", "value": 1800, "alias": "良好"},
            {"rating": "needs_improvement", "value": 3000, "alias": "需改进"},
            {"rating": "poor", "alias": "差"}
          ]
        },
        "lcp": {
          "attributes.vital.metric": "lcp",
          "attributes.vital.value": 250,
          "display.rating_config": [
            {"rating": "good", "value": 2500, "alias": "良好"},
            {"rating": "needs_improvement", "value": 4000, "alias": "需改进"},
            {"rating": "poor", "alias": "差"}
          ]
        },
        "inp": {
          "attributes.vital.metric": "inp",
          "attributes.vital.value": 86,
          "display.rating_config": [
            {"rating": "good", "value": 200, "alias": "良好"},
            {"rating": "needs_improvement", "value": 500, "alias": "需改进"},
            {"rating": "poor", "alias": "差"}
          ]
        },
        "cls": {
          "attributes.vital.metric": "cls",
          "attributes.vital.value": 0.023,
          "display.rating_config": [
            {"rating": "good", "value": 0.1, "alias": "良好"},
            {"rating": "needs_improvement", "value": 0.25, "alias": "需改进"},
            {"rating": "poor", "alias": "差"}
          ]
        }
      }
    },
    {
      "key": "loading_timing",
      "type": "waterfall",
      "data": {
        "unit": "ms",
        "total_duration": 200,
        "groups": [
          {
            "alias": "TTFB 分解",
            "phases": [
              {
                "key": "prepare",
                "alias": "浏览器准备",
                "start": 0,
                "duration": 1.2,
                "hover": {
                  "title": "浏览器准备与重定向",
                  "description": "浏览器正式发出网络请求前的准备时间，包括地址重定向和 Service Worker 启动等工作。",
                  "user_experience": "浏览器正在确定最终地址和请求方式，尚未连接目标服务器。",
                  "source": {
                    "label": "web.dev · Time to First Byte",
                    "url": "https://web.dev/articles/ttfb"
                  }
                }
              },
              {"key": "dns", "alias": "DNS 查询", "start": 4.2, "duration": 3.8},
              {"key": "connect", "alias": "网络连接建立", "start": 8, "duration": 10},
              {"key": "first_byte", "alias": "等待首字节", "start": 18, "duration": 83.7}
            ]
          },
          {
            "alias": "页面加载",
            "phases": [
              {"key": "dom_processing", "alias": "内容传输与 DOM 处理", "start": 101.7, "duration": 38.3},
              {"key": "resource_load", "alias": "剩余资源加载", "start": 140, "duration": 35},
              {"key": "page_stable", "alias": "页面趋于稳定", "start": 175, "duration": 25}
            ]
          }
        ],
        "markers": [
          {
            "key": "TTFB",
            "field_name": "TTFB",
            "value": 101.7,
            "hover": {
              "title": "TTFB（首字节时间）",
              "description": "从开始请求页面到浏览器收到服务器响应首字节的耗时，包含重定向、DNS 解析、建立连接和服务端处理时间。",
              "user_experience": "请求发出后等待服务器首次回应的时间，过慢时页面会一直停在空白等待状态。",
              "source": {
                "label": "web.dev · Time to First Byte",
                "url": "https://web.dev/articles/ttfb"
              }
            }
          },
          {"key": "FCP", "field_name": "FCP", "value": 120},
          {"key": "LCP", "field_name": "LCP", "value": 250}
        ],
        "milestones": [
          {
            "key": "dom_complete",
            "field_name": "attributes.view.dom_complete",
            "value": 170,
            "hover": {
              "title": "DOM Complete",
              "description": "浏览器认为文档和初始子资源已经加载完成，之后仍可能出现异步请求或页面变化。",
              "user_experience": "页面主体已经出现，最后一批图片、样式或嵌入内容完成补齐。",
              "source": {
                "label": "W3C · Navigation Timing Level 2",
                "url": "https://www.w3.org/TR/navigation-timing-2/"
              }
            }
          },
          {"key": "load_event", "field_name": "attributes.view.load_event", "value": 175},
          {"key": "page_stable", "field_name": "attributes.view.loading_time", "value": 200}
        ]
      }
    }
  ]
}
```

| 字段                      | 取值规则                                                          |
| ----------------------- | ------------------------------------------------------------- |
| `duration`              | 所取结束时间 − 最早快照的 `start_time`，单位微秒（`us`），复用 `view_config` 中的 `duration` 字段 *[1]* |
| `is_active`             | 与 [`timeline.status`](#2122-response) 共用结束与 4 小时过期判定：未收到 `end` 快照且距离开始时间未满 4 小时时为 `true`，已结束或已过期时为 `false` |

- *[1] 在同一应用、会话和页面内，有 `end` 取结束快照，否则取最近快照。*

`loading_timing` 仅用于首次加载，`total_duration` 取 `attributes.view.loading_time`，缺失时省略。`page_stable` 仅用于自动 Loading Time。

##### 8）Session

```json
{
  "span_id": "35cbe1aaf204b985",
  "overview": {
    "title": "session",
    "badges": [
      {"field_name": "duration", "value": 758000000},
      {"field_name": "is_active", "value": true}
    ],
    "items": [
      {"field_name": "display.span_type", "field_alias": "类型", "value": "Session", "alias": "Session"},
      {"field_name": "app_name", "value": "rum-demo"},
      {"field_name": "enter_url_template", "field_alias": "入口页面", "value": "/"},
      {"field_name": "exit_url_template", "field_alias": "退出页面", "value": "/order"},
      {"field_name": "start_time", "value": 1785999805000000},
      {"field_name": "end_time", "value": null},
      {"field_name": "attributes.user.id", "value": "user-001"},
      {"field_name": "resource.deployment.environment.name", "value": "prod"}
    ]
  },
  "sections": [
    {
      "key": "key_info",
      "type": "summary_cards",
      "data": {
        "duration": {"duration": 758000000, "is_active": true},
        "counts": {
          "view_count": 5,
          "action_count": 18,
          "request_count": 98,
          "request_error_count": 2,
          "js_error_count": 1
        }
      }
    }
  ]
}
```

`key_info` 直接复用 Session 预计算与列表聚合的同名字段；持续时长 `duration`（单位微秒 `us`）与存活状态 `is_active`（布尔值）与同一会话的 [`timeline.duration`、`timeline.status`](#2122-response) 共用结束与 4 小时过期判定规则（`status == "active"` 时 `is_active` 为 `true`）。

| `key_info.data.counts` 字段 | 统计口径 |
| --- | --- |
| `view_count` | 访问页面数，按 `attributes.view.id` 去重 |
| `action_count` | 操作数 |
| `request_count` | XHR 和 Fetch 请求数 |
| `request_error_count` | 上述请求中 `status.code=2` 的数量 |
| `js_error_count` | `attributes.error.source` 为 `window.error` 或 `unhandledrejection` 的错误数 |

##### 9）WebSocket

```json
{
  "overview": {
    "title": "websocket.close",
    "badges": [
      {"field_name": "elapsed_time", "value": 15200},
      {"field_name": "attributes.websocket.phase", "value": "close"}
    ]
  },
  "sections": [
    {
      "key": "key_info_list",
      "type": "key_value_list",
      "items": [
        {"field_name": "attributes.url.full", "value": "wss://example.com/stream"},
        {"field_name": "attributes.websocket.connection.id", "value": "ws-001"},
        {"field_name": "attributes.websocket.close.code", "value": 1000},
        {"field_name": "attributes.websocket.close.was_clean", "value": true},
        {"field_name": "attributes.websocket.close.reason", "value": "normal closure"}
      ]
    }
  ]
}
```

| `attributes.websocket.phase` | 连接地址、连接 ID 之外的字段 |
| --- | --- |
| `connect` | 无 |
| `open` | 无 |
| `error` | `attributes.websocket.error.phase` |
| `close` | `attributes.websocket.close.code`<br />`attributes.websocket.close.was_clean`<br />`attributes.websocket.close.reason` |

##### 10）Custom

`sections` 返回 `[]`。Span、Attributes 和 Resource 读取 `origin_data`。

### 2.12 timeline - 会话时间线

POST /rum/search/timeline/

按 `session_id` 或 `view_id` 二选一查询，无需传 `mode`。不分页，单次最多读取 `10000` 条记录。

#### 2.12.1 Request

| 参数名称 | 类型 | 必填 | 描述 |
|----------|------|------|------|
| bk_biz_id | Integer | 是 | 业务 ID |
| app_name | String | 是 | 应用名称 |
| session_id | String | 否 | 会话 ID，对应 `attributes.session.id`，与 `view_id` 二选一 |
| view_id | String | 否 | 视图 ID，对应 `attributes.view.id`，与 `session_id` 二选一 |

```json
{"bk_biz_id": 2, "app_name": "rum-demo", "session_id": "sess-001"}
```

```json
{"bk_biz_id": 2, "app_name": "rum-demo", "view_id": "view-001"}
```

#### 2.12.2 Response

| 参数名称       | 类型             | 描述                                                                                                                    |
| ---------- | -------------- | --------------------------------------------------------------------------------------------------------------------- |
| start_time | Number | 会话或 View 的开始时间，Unix 毫秒级时间戳 |
| end_time   | Number | 会话或 View 的结束或观测截止时间，Unix 毫秒级时间戳 |
| duration | Number | 会话或 View 的持续时长，单位毫秒 |
| status | String | 按 `session_id` 查询时表示会话状态，按 `view_id` 查询时表示该页面的状态，见下表 |
| tree       | Array[Node]    | 节点树，顶层为 View 节点，按 `origin_data.start_time` 升序。按 `view_id` 查询时只有一个 View 节点 |
| records    | Array[TimelineRecord] | 通过 `span_id` 关联节点。每项包含 `origin_data` 中的展示字段和可选的 `sections` |

| status | 含义 |
| --- | --- |
| `ended` | 已结束 |
| `expired` | 已过期 |
| `active` | 存活中（推定） |

无匹配记录时返回“记录不存在”错误。客户端通过 `Accept-Encoding` 协商 Gzip，压缩响应带有 `Content-Encoding: gzip`。

- Node

| 参数名称 | 类型 | 描述 |
|----------|------|------|
| span_id | String | 对应 `records[].span_id` |
| children | Array[Node] | [a] 可选，按开始时间升序<br />[b] Resource、Error 和 Long Task 节点按 `attributes.action.ids` 挂到命中的每个 Action *[1]*<br />[c] 缺少 `attributes.action.ids` 的历史成员按 `attributes.action.id` 匹配 Action *[1]*<br />[d] Action 和其余未匹配的成员直属 View |

- *[1] `attributes.action.ids` 只匹配同一 Session 和 View 内 Action 的 `attributes.action.id`。空数组或缺少 Session ID 表示不建立关联。历史单值关联按时间线的 Session 和 View 分组匹配。*

```json
{
  "start_time": 1788451565200,
  "end_time": 1788451625500,
  "duration": 60300,
  "status": "ended",
  "tree": [
    {
      "span_id": "34e3b6ff1943346c",
      "children": [
        {
          "span_id": "e121536e5ae785a0",
          "children": [{"span_id": "7d2f09b6f8bc31aa"}, {"span_id": "c49ddfc2ac5214d7"}]
        },
        {"span_id": "8e301ac709bd42bb"},
        {"span_id": "9d199175096474e4"}
      ]
    }
  ],
  "records": [
    {
      "origin_data": {
        "start_time": 1788451565200000,
        "span_name": "/order/submit",
        "attributes": {
          "span_type": "view",
          "view.id": "view-001",
          "view.url_template": "/order/submit",
          "view.url": "https://example.com/order/submit",
          "browser.viewport.width": 1440,
          "browser.viewport.height": 900,
          "view.loading_type": "initial_load"
        },
        "status": {}
      },
      "span_id": "34e3b6ff1943346c",
      "sections": [
        {
          "key": "key_info_list",
          "type": "key_value_list",
          "items": [
            {"field_name": "attributes.view.url", "value": "https://example.com/order/submit"},
            {"field_name": "attributes.view.loading_type", "value": "initial_load"}
          ]
        },
        {
          "key": "key_info",
          "type": "summary_cards",
          "data": {
            "duration": {"duration": 60300000, "is_active": false},
            "loading": {"attributes.view.loading_type": "initial_load", "attributes.view.loading_time": 200}
          }
        },
        {
          "key": "web_vitals",
          "type": "summary_cards",
          "data": {
            "ttfb": {
              "attributes.vital.value": 101.7,
              "display.rating_config": [
                {"rating": "good", "value": 800, "alias": "良好"},
                {"rating": "needs_improvement", "value": 1800, "alias": "需改进"},
                {"rating": "poor", "alias": "差"}
              ]
            },
            "fcp": {
              "attributes.vital.value": 120,
              "display.rating_config": [
                {"rating": "good", "value": 1800, "alias": "良好"},
                {"rating": "needs_improvement", "value": 3000, "alias": "需改进"},
                {"rating": "poor", "alias": "差"}
              ]
            },
            "lcp": {
              "attributes.vital.value": 250,
              "display.rating_config": [
                {"rating": "good", "value": 2500, "alias": "良好"},
                {"rating": "needs_improvement", "value": 4000, "alias": "需改进"},
                {"rating": "poor", "alias": "差"}
              ]
            },
            "inp": {
              "attributes.vital.value": 86,
              "display.rating_config": [
                {"rating": "good", "value": 200, "alias": "良好"},
                {"rating": "needs_improvement", "value": 500, "alias": "需改进"},
                {"rating": "poor", "alias": "差"}
              ]
            },
            "cls": {
              "attributes.vital.value": 0.023,
              "display.rating_config": [
                {"rating": "good", "value": 0.1, "alias": "良好"},
                {"rating": "needs_improvement", "value": 0.25, "alias": "需改进"},
                {"rating": "poor", "alias": "差"}
              ]
            }
          }
        },
        {
          "key": "loading_timing",
          "type": "waterfall",
          "data": {
            "unit": "ms",
            "total_duration": 200,
            "groups": [
              {
                "alias": "TTFB 分解",
                "phases": [
                  {"key": "prepare", "alias": "浏览器准备", "start": 0, "duration": 1.2},
                  {"key": "dns", "alias": "DNS 查询", "start": 4.2, "duration": 3.8},
                  {"key": "connect", "alias": "网络连接建立", "start": 8, "duration": 10},
                  {"key": "first_byte", "alias": "等待首字节", "start": 18, "duration": 83.7}
                ]
              },
              {
                "alias": "页面加载",
                "phases": [
                  {"key": "dom_processing", "alias": "内容传输与 DOM 处理", "start": 101.7, "duration": 38.3},
                  {"key": "resource_load", "alias": "剩余资源加载", "start": 140, "duration": 35},
                  {"key": "page_stable", "alias": "页面趋于稳定", "start": 175, "duration": 25}
                ]
              }
            ],
            "markers": [
              {"key": "TTFB", "field_name": "TTFB", "value": 101.7},
              {"key": "FCP", "field_name": "FCP", "value": 120},
              {"key": "LCP", "field_name": "LCP", "value": 250}
            ]
          }
        }
      ]
    },
    {
      "origin_data": {
        "span_name": "click .submit-btn",
        "start_time": 1788451565200000,
        "elapsed_time": 432000,
        "attributes": {
          "span_type": "action",
          "action.id": "action-001",
          "action.type": "click",
          "action.target.tag": "button",
          "action.target.selector": "button.submit-btn",
          "action.target.path": ["button.submit-btn", "form#checkout", "body"]
        },
        "status": {}
      },
      "span_id": "e121536e5ae785a0"
    },
    {
      "origin_data": {
        "span_name": "POST /api/orders",
        "start_time": 1788451565200000,
        "elapsed_time": 128000,
        "attributes": {
          "span_type": "resource",
          "action.ids": ["action-001"],
          "resource.type": "fetch",
          "url.full": "https://example.com/api/orders",
          "http.request.method": "POST",
          "resource.size": 2048,
          "http.response.status_code": 200
        },
        "status": {}
      },
      "span_id": "7d2f09b6f8bc31aa"
    },
    {
      "origin_data": {
        "span_name": "db.svg",
        "start_time": 1788451565240000,
        "elapsed_time": 60300,
        "attributes": {
          "span_type": "resource",
          "resource.type": "image",
          "http.response.status_code": 200
        },
        "status": {}
      },
      "span_id": "8e301ac709bd42bb"
    },
    {
      "origin_data": {
        "span_name": "longTask",
        "start_time": 1788451565330000,
        "elapsed_time": 123500,
        "attributes": {
          "span_type": "long_task",
          "action.ids": ["action-001"]
        },
        "status": {}
      },
      "span_id": "c49ddfc2ac5214d7"
    },
    {
      "origin_data": {
        "span_name": "TypeError: Cannot read properties of undefined (reading 'name')",
        "start_time": 1788451565460000,
        "elapsed_time": 123500,
        "attributes": {
          "span_type": "error"
        },
        "status": {}
      },
      "span_id": "9d199175096474e4",
      "sections": [
        {
          "key": "key_info",
          "type": "summary_cards",
          "data": {"error_type": {"events.attributes.exception.type": "TypeError"}}
        }
      ]
    }
  ]
}
```

时间线记录按 Span 类型返回展示字段。缺少状态值时，`origin_data.status` 为空对象。View 的 `sections` 包含有值的停留时长、加载信息、Web Vitals 和加载时序，Error 的 `sections` 提供异常类型。完整记录通过 `record_detail/` 查询，见 §2.11。

View 的 `origin_data.start_time` 取同组 View 快照中最小的有效 `start_time`，单位为微秒。按 `view_id` 查询且有有效快照时间时，响应根 `start_time` 将该值换算为毫秒。

时间线的展示字段见 [2.12.3 展示取值](#2123-展示取值) 和 [2.12.4 展示取值（新版时间轴）](#2124-展示取值新版时间轴)。

#### 2.12.3 展示取值

路径以 `$.` 开头时相对响应根，其余路径相对 `records[]` 中 `span_id` 匹配的记录，`sections.<key>` 表示 `key` 为 `<key>` 的区块。`origin_data.attributes` 中的键可包含点号。

- View 节点

| 展示项 | 字段 | 说明 |
|--------|------|------|
| 标题 | `origin_data.span_name` | -- |
| 时间 | `origin_data.start_time` | 微秒，展示为 `HH:mm:ss` |
| 路由类型 | `origin_data.attributes.view.loading_type` | -- |
| 停留时长 | `sections.key_info.data.duration.duration` | 微秒 |
| 页面是否活跃 | `sections.key_info.data.duration.is_active` | 页面关闭或过期后为 `false` |
| Vitals 值 | `sections.web_vitals.data.<metric>.attributes.vital.value` | `<metric>` 取 `ttfb`、`fcp`、`lcp`、`inp`、`cls` |
| Vitals 评级 | `sections.web_vitals.data.<metric>.display.rating_config` | -- |
| 加载时序 | `sections.loading_timing.data` | -- |
| 视图退出 | `$.end_time` | 毫秒，仅 `$.status = ended` 时展示在最后一个 View 节点 |
| 请求数 | `origin_data.attributes.resource.type` | 统计子树中取值为 `xhr` 或 `fetch` 的节点数 |
| 操作数 | `origin_data.attributes.span_type` | 统计子节点中取值为 `action` 的节点数 |
| 异常数 | `origin_data.attributes.span_type`<br />`origin_data.status.code` | 统计子树中符合错误筛选条件的节点数 |

- Span 节点

| 展示项 | 字段 | 说明 |
|--------|------|------|
| 标题 | `origin_data.span_name` | -- |
| 时间 | `origin_data.start_time` | 微秒，展示为 `HH:mm:ss` |
| 类型标签 | `origin_data.attributes.span_type`<br />`origin_data.attributes.resource.type` | Resource 展示为 `Resource(<resource.type>)` |
| 耗时 | `origin_data.elapsed_time` | 微秒 |
| 状态码 | `origin_data.attributes.http.response.status_code` | 仅 Resource 返回 |
| 静态资源分组 | `origin_data.attributes.resource.type` | 相邻同级 Resource 中取值不为 `xhr` 或 `fetch` 的节点合并为一组 |
| 筛选：动作 | `origin_data.attributes.span_type` | 取值为 `action` |
| 筛选：请求 | `origin_data.attributes.resource.type` | 取值为 `xhr` 或 `fetch` |
| 筛选：错误 | `origin_data.attributes.span_type`<br />`origin_data.status.code` | `span_type = error` 或 `status.code = 2` |

#### 2.12.4 展示取值（新版时间轴）

##### 1）会话与 View 节点

| 展示项       | 字段                                                                                                  | 说明                                                      |
| ------------ | ----------------------------------------------------------------------------------------------------- | --------------------------------------------------------- |
| 会话日期     | `$.start_time`                                                                                        | 毫秒时间戳，展示日期                                      |
| 会话总时长   | `$.duration`                                                                                          | 毫秒                                                      |
| 会话结束时间 | `$.end_time`                                                                                          | 毫秒时间戳，仅 `$.status = ended` 时展示                  |
| 页面标题     | `origin_data.attributes.view.url_template`<br />`origin_data.span_name`                               | 优先取页面路径模板，缺失时取 Span 名称                    |
| 页面链接     | `origin_data.attributes.view.url`                                                                     | 完整 URL                                                  |
| 进入时间     | `origin_data.start_time`                                                                               | 微秒，展示为 `HH:mm:ss.SSS`                               |
| View 排序    | `origin_data.start_time` | 按微秒时间戳切换升降序 |
| 加载类型     | `origin_data.attributes.view.loading_type`<br />`sections.key_info.data.loading["attributes.view.loading_type"]`                                      | 展示枚举别名                                              |
| 加载耗时     | `sections.key_info.data.loading["attributes.view.loading_time"]`                                      | 毫秒                                                      |
| 页面加载时序 | `sections.loading_timing.data`                                                                        | 首次加载且有时序数据时展示，见 [Span 详情 · View](#7view) |
| 视口         | `origin_data.attributes.browser.viewport.width`<br />`origin_data.attributes.browser.viewport.height` | 宽高齐全时展示为「宽 × 高」                               |
| Vitals 值    | `sections.web_vitals.data.<metric>["attributes.vital.value"]`                                         | CLS 无单位，其余为毫秒。缺失显示 `--`，零值显示 `0` *[1]* |
| Vitals 评级  | `sections.web_vitals.data.<metric>["display.rating_config"]`                                          | 按该指标的阈值顺序匹配                                    |
| Vitals 提示  | `sections.web_vitals.data.<metric>.hover`                                                            | 有值时展示指标说明                                        |

- *[1] `<metric>` 按展示顺序取 `lcp`、`inp`、`cls`、`fcp`、`ttfb`。*

##### 2）Span 节点

**表格字段**

| 列名     | 取值字段                                                     | 展示规则                                             |
| -------- | ------------------------------------------------------------ | ---------------------------------------------------- |
| 时间     | `origin_data.start_time`                                     | 微秒时间戳，显示为 `HH:mm:ss.SSS`                    |
| 事件名称 | `origin_data.span_name`<br />`origin_data.links[0].trace_id` | 名称后展示徽章。Resource 有关联 Trace 时追加跳转入口       |
| 补充信息 | 见「补充信息」表                                             | 按事件类型展示                                       |
| 资源大小 | `origin_data.attributes.resource.size`                       | 仅 Resource 展示，单位为字节，缺失时显示 `--`        |
| 耗时     | `origin_data.elapsed_time`                                   | 微秒                                                 |

**徽章**

| 事件             | 徽章       | 取值字段                                                                | 展示规则                                                                |
| -------------- | ---------- | ----------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| Resource *[1]* | 资源类型   | `origin_data.attributes.resource.type`                                  | 展示原值，如 `img`、`xhr`                                               |
| Resource       | 请求方法   | `origin_data.attributes.http.request.method`                            | 仅 `xhr`、`fetch` 展示，如 `POST`                                       |
| Resource       | 状态码     | `origin_data.attributes.http.response.status_code`                      | 仅 `xhr`、`fetch` 展示，如 `200`、`500`                                 |
| Action         | 操作类型   | `origin_data.attributes.action.type`                                    | 展示原值，如 `click`                                                    |
| Action         | 目标元素   | `origin_data.attributes.action.target.tag`                              | 标签名加尖括号，如 `<button>`                                           |
| Action         | 异常点击   | `origin_data.attributes.action.frustration.type`                        | 展示枚举别名，如 `dead_click` 显示「无响应点击」                        |
| Long Task      | 长任务类型 | `origin_data.attributes.long_task.entry_type`                           | 展示枚举别名，如 `long-animation-frame` 显示「长动画帧」                |
| Error          | 异常类型   | `sections.key_info.data.error_type["events.attributes.exception.type"]` | 展示异常类型名，如 `TypeError`                                          |
| Custom         | 失败       | `origin_data.status.code`                                               | 取值为 `2` 时显示「失败」                                               |

- *[1] 前端用 `IntersectionObserver` 监听 Resource 行进入列表视口，将 Trace ID 去重后每批最多取 20 个，以逗号拼入 `query`，携带 `bk_biz_id` 调用全局检索接口 `GET /rest/v2/overview/search/`。接口通过 SSE 流式返回结果，前端用 `fetch` 逐帧读取，收到 `type = trace` 的命中项即显示对应行的「关联 Trace」入口。*

**补充信息**（单项展示值，多项展示名称和值）

| 事件      | 补充信息          | 取值字段                                                                                                                             | 展示规则                                                            |
| --------- | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------- |
| Resource  | 资源链接          | `origin_data.attributes.url.full`                                                                                                    | 完整 URL                                                            |
| Action    | 目标元素 Selector | `origin_data.attributes.action.target.selector`                                                                                      | 浮层展示完整 Selector                                               |
| Action    | DOM 层级          | `origin_data.attributes.action.target.path`                                                                                          | 浮层按数组倒序展示，最后一项为目标元素                              |
| Long Task | 阻塞耗时          | `origin_data.attributes.long_task.blocking_duration`                                                                                 | 毫秒                                                                |
| Long Task | 脚本与耗时        | `origin_data.events[].attributes["long_task.script.source_url"]`<br />`origin_data.events[].attributes["long_task.script.duration"]` | 逐条事件配对展示 URL 和耗时。脚本总耗时为已上报耗时之和，单位为毫秒 |
| Error     | 错误位置          | `origin_data.attributes.code.filepath`<br />`origin_data.attributes.code.lineno`<br />`origin_data.attributes.code.column`           | 按文件、行、列拼接已有值，如 `dashboard.js:142:18`                  |
| Error     | 错误来源          | `origin_data.attributes.error.source`                                                                                                | 展示来源，如 `window.error`                                         |
| Custom    | 错误消息          | `origin_data.status.message`                                                                                                         | 展示失败原因                                                        |
| Custom    | 业务耗时          | --                                                                                                                                   | 上报字段和单位待定                                                  |

##### 3）折叠、计数与筛选

**连续同级事件的合并规则**

| 事件类型      | 事件条件 *[1]*                                                                                    | 组内须相同的字段                        |
| ------------- | ------------------------------------------------------------------------------------------------- | --------------------------------------- |
| Action        | `attributes.span_type = action`，且 `children` 缺省或为 `[]` *[2]*                                | 无，`span_name` 可不同                  |
| 静态 Resource | `attributes.span_type = resource`，且 `attributes.resource.type` 取 `xhr`、`fetch` 以外的资源类型 | `attributes.resource.type`              |
| Fetch 静态资源 | `attributes.span_type = resource`，且 `attributes.resource.type = fetch`，URL 命中静态资源后缀 *[3]* | `attributes.resource.type`，`span_name` 可不同 |
| 请求 Resource | `attributes.span_type = resource`，且 `attributes.resource.type` 为 `xhr` 或未命中静态资源后缀的 `fetch` | `attributes.resource.type`、`span_name` |
| 其他 Span     | 其余事件类型                                                                                      | `attributes.span_type`、`span_name`     |

- *[1] 开启「连续同类事件」后，按 `tree` 顺序合并同一父节点下连续满足条件的事件。`children` 取自树节点，其余字段相对 `origin_data`。*
- *[2] 有子节点的 Action 单独成行，前后分别分组。「Action 关联事件」控制该行子事件的收起与展开。*
- *[3] 取 `attributes.url.full` 路径最后一段的扩展名，忽略大小写、查询参数和片段。静态资源后缀为 `js`、`mjs`、`css`、`png`、`jpg`、`jpeg`、`gif`、`svg`、`webp`、`avif`、`ico`、`woff`、`woff2`、`ttf`、`otf`、`eot`、`mp3`、`mp4`、`webm`、`ogg`、`wasm`。Fetch 请求的 URL 缺失、无后缀或以 `.json` 结尾时，按普通请求处理。*

**折叠标记中的事件数与异常数**

| 标记所在行 *[1]* | 灰色标记统计谁                                        | 红色标记统计谁                                        | 示例（灰色 / 红色）                                               |
| ---------------- | ----------------------------------------------------- | ----------------------------------------------------- | ----------------------------------------------------------------- |
| 折叠后保留的第一行 | 同组事件总数，含当前展示的首行                        | 收起的事件中有几条出错                                | 3 次相同请求合为一组，仅第 3 次失败：灰色 `+3`、红色 `1`          |
| Action 行        | 该 Action 的直接子事件，取 `children[]` 长度          | 直接子事件中同时符合「请求」和「错误」的事件          | 子事件为成功请求、失败请求、Error 各 1 条 → `3 / 1`               |
| View 行          | 该 View 的全部后代，按 `span_id` 去重，排除 View 自身 | 同一批去重事件中所有符合「错误」的事件                | View 下只有上例 Action 及其 3 个子事件，Action 本身正常 → `4 / 2` |

- *[1] 点击标记可展开或收起对应事件。默认开启「连续同类事件」和「Action 关联事件」，关闭「中间 View」，三项偏好由前端 `StorageCache` 保存。*

**筛选**

| 筛选项     | 字段                                                                                                              | 匹配条件                                                                                      |
| ---------- | ----------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| 搜索       | `origin_data.span_name`                                                                                           | 名称包含搜索词，忽略大小写。保留命中节点及其祖先                                              |
| 动作       | `origin_data.attributes.span_type`                                                                                | 取值为 `action`                                                                               |
| 请求       | `origin_data.attributes.resource.type`                                                                            | 取值为 `xhr` 或 `fetch`                                                                       |
| 慢节点     | `origin_data.elapsed_time`                                                                                        | 大于 `500,000` 微秒（500 ms）                                                                 |
| 错误       | `origin_data.attributes.span_type`<br />`origin_data.status.code` | `span_type = error` 或 `status.code = 2` |
| 第三方资源 | `origin_data.attributes.span_type`<br />`origin_data.attributes.resource.type`                                    | 当前匹配 `xhr`、`fetch` 以外的 Resource，域名归属规则待定                                     |

### 2.13 total - 检索结果总数

POST /rum/search/total/

**请求**

```json
{
  "bk_biz_id": 2, "app_name": "rum-demo", "mode": "span",
  "start_time": 1785999600, "end_time": 1785999720,
  "filters": [], "query_string": ""
}
```

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `bk_biz_id` | Integer | 是 | 业务 ID |
| `app_name` | String | 是 | 应用名称 |
| `mode` | String | 否 | `span`、`view`、`session`，默认 `span` |
| `start_time` | Integer | 是 | 开始时间，Unix 秒时间戳 |
| `end_time` | Integer | 是 | 结束时间，Unix 秒时间戳 |
| `filters` | Array[Filter] | 否 | 见 [Filter](#11-filter)，默认 `[]` |
| `query_string` | String | 否 | 查询字符串，默认 `""` |

- *[1] 与 `list_records` 使用相同的应用权限、时间范围和筛选条件，计数不受分页参数影响。*

**响应**

```json
{"total": 12}
```

| `mode` | `total` 计数对象 | `time_series` 分组 |
| --- | --- | --- |
| `span` | 匹配的原始 Span 记录 | 按 `attributes.span_type` 分组 |
| `view` | 匹配记录中的 `attributes.view.id` 去重数 | 单个 View 系列 |
| `session` | 匹配记录中的 `attributes.session.id` 去重数 | 单个 Session 系列 |

- *[1] `total` 为整数，无匹配结果时为 `0`。*
- *[2] View、Session 在原始表上按非空 ID 去重，包含命中筛选的子 Span，不要求生命周期开始记录存在；配置预聚合表时查询对应层级表。*

### 2.14 time_series - 检索结果趋势

POST /rum/search/time_series/

**请求**

```json
{
  "bk_biz_id": 2, "app_name": "rum-demo", "mode": "span",
  "start_time": 1785999600, "end_time": 1785999720,
  "filters": [], "query_string": "", "interval": "auto"
}
```

公共参数见 [total](#213-total---检索结果总数)。`interval` 默认为 `"auto"`，也可传正整数指定间隔（秒）。

`"auto"` 与事件时序接口使用同一规则，按查询时间范围调用 `get_auto_interval(60, start_time, end_time, factor=10)`。

**响应**

```json
{
  "series": [
    {
      "dimensions": {"attributes.span_type": "resource"}, "target": "count(_index){attributes.span_type=resource}",
      "datapoints": [[6, 1785999600000], [4, 1785999660000]],
      "metric_field": "_result_", "alias": "_result_", "stat": {},
      "type": "bar", "dimensions_translation": {}, "unit": ""
    },
    {
      "dimensions": {"attributes.span_type": "error"}, "target": "count(_index){attributes.span_type=error}",
      "datapoints": [[1, 1785999600000], [1, 1785999660000]],
      "metric_field": "_result_", "alias": "_result_", "stat": {},
      "type": "bar", "dimensions_translation": {}, "unit": ""
    }
  ],
  "metrics": [],
  "query_config": {"interval": 60}
}
```

- *[1] `series` 沿用 [Series 协议](#272-response)，`datapoints` 为 `[数量, 毫秒时间戳]`，`query_config.interval` 返回实际分桶秒数。*
- *[2] Span 按 `attributes.span_type` 分组；View、Session 不分组，`dimensions` 为 `{}`。*
- *[3] View、Session 在每个时间桶内独立去重，同一 ID 可出现在多个桶中；整段时间的去重总数以 `total` 接口为准，不能将各桶相加。*
- *[4] 原始表按 `end_time` 分桶，预聚合表按 `start_time` 分桶；序列内的空数据点补 `0`，无匹配序列时 `series` 为 `[]`。*

## 3 详情页关联数据获取

以下时间范围查询均以当前记录的 `end_time`（由微秒换算为 Unix 秒级时间戳）为基准。Session 详情的会话概况计数复用 Session 预计算与列表聚合字段，由 `record_detail` 直接返回，见 [8）Session](#8session)。

### 3.1 Action

POST /rum/search/statistics/

统计同一业务、应用、会话和页面内关联当前操作的子记录数量 *[1]*。点击大于 `0` 的计数切换到「链路上下文」并按对应类型筛选。

| 关联信息 | `cal_type` | `field` | 其他参数 |
| --- | --- | --- | --- |
| 资源数（`resource`） *[2]* | `count` | `attributes.span_type` | `time_shifts=["0s"]`<br />`group_by=["attributes.span_type"]` |
| 异常数（`error`） | `count` | `attributes.span_type` | `time_shifts=["0s"]`<br />`group_by=["attributes.span_type"]` |
| 长任务数量（`long_task`） | `count` | `attributes.span_type` | `time_shifts=["0s"]`<br />`group_by=["attributes.span_type"]` |

**请求**

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "group_name": "origin",
  "cal_type": "count",
  "field": "attributes.span_type",
  "start_time": 1788365165,
  "end_time": 1788537965,
  "baseline": "0s",
  "time_shifts": ["0s"],
  "filters": [
    {"key": "attributes.action.ids", "operator": "equal", "value": ["action-001"]},
    {"key": "attributes.session.id", "operator": "equal", "value": ["sess-001"]},
    {"key": "attributes.view.id", "operator": "equal", "value": ["view-001"]},
    {"key": "attributes.span_type", "operator": "equal", "value": ["resource", "error", "long_task"]}
  ],
  "group_by": ["attributes.span_type"]
}
```

**响应**

```json
{
  "total": 3,
  "data": [
    {
      "dimensions": {"attributes.span_type": "resource"},
      "0s": 8,
      "growth_rates": {"0s": 0},
      "proportions": {"0s": 80}
    },
    {
      "dimensions": {"attributes.span_type": "error"},
      "0s": 1,
      "growth_rates": {"0s": 0},
      "proportions": {"0s": 10}
    },
    {
      "dimensions": {"attributes.span_type": "long_task"},
      "0s": 1,
      "growth_rates": {"0s": 0},
      "proportions": {"0s": 10}
    }
  ]
}
```

- *[1] 查询时间范围为 `[end_time - 1d, end_time + 1d]`。*
- *[2] `resource` 分组包含 XHR、Fetch 请求及脚本、图片等静态资源加载。*

### 3.2 Long Task

POST /rum/search/timeline/

点击「关联操作」的「点击查看详情」切换到「链路上下文」，按当前页面的 `view_id` 查询时间线 *[1]*，在 `records` 中按 `origin_data.attributes["action.id"]` 匹配 `attributes.action.ids` 并高亮定位（响应结构见 [2.12.2 Response](#2122-response)）。

**请求**

```json
{"bk_biz_id": 2, "app_name": "rum-demo", "view_id": "view-001"}
```

- *[1] `attributes.action.ids` 由 `record_detail` 返回，显式 `[]` 表示无关联操作，字段缺失时回退取历史字段 `attributes.action.id`。*

### 3.3 Error

POST /rum/search/statistics/

按错误来源匹配同一错误 *[1]*，统计影响范围与 `24` 小时发生趋势。

| `attributes.error.source` | 匹配字段 |
| --- | --- |
| `window.error` | [a] `attributes.code.filepath`<br />[b] `attributes.code.lineno`<br />[c] `attributes.code.column`<br />[d] `events.attributes.exception.type` |
| `resource` | `attributes.url.full` |
| `csp` | [a] `attributes.csp.effective_directive`<br />[b] `attributes.csp.disposition`<br />[c] `attributes.csp.blocked_uri` |
| `blank_screen` | [a] `attributes.view.url_template`<br />[b] `attributes.blank_screen.reason` |
| `unhandledrejection`、`console`、`custom` | [a] `events.attributes.exception.message`<br />[b] `events.attributes.exception.type` |

| 关联信息 | `cal_type` | `field` | 其他参数 |
| --- | --- | --- | --- |
| 影响用户数 *[2]* *[3]* | `distinct` | `attributes.user.id` | `time_shifts=["0s", "{end_time-start_time}s"]` |
| 发生次数 *[2]* | `count` | `attributes.span_type` | `time_shifts=["0s"]` |
| 影响会话数 *[2]* | `distinct` | `attributes.session.id` | `time_shifts=["0s"]` |
| 24 小时趋势 *[4]* | `count` | `attributes.span_type` | `time_shifts=["0s"]`<br />`group_by=["time"]`<br />`interval=3600` |

**请求（`window.error` 影响用户数）**

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "group_name": "origin",
  "cal_type": "distinct",
  "field": "attributes.user.id",
  "start_time": 1788365226,
  "end_time": 1788538026,
  "baseline": "0s",
  "time_shifts": ["0s", "172800s"],
  "filters": [
    {"key": "attributes.span_type", "operator": "equal", "value": ["error"]},
    {"key": "attributes.error.source", "operator": "equal", "value": ["window.error"]},
    {"key": "attributes.code.filepath", "operator": "equal", "value": ["https://example.com/static/js/app.js"]},
    {"key": "attributes.code.lineno", "operator": "equal", "value": ["9"]},
    {"key": "attributes.code.column", "operator": "equal", "value": ["654249"]},
    {"key": "events.attributes.exception.type", "operator": "equal", "value": ["TypeError"]}
  ],
  "group_by": []
}
```

**响应（影响用户数）**

```json
{
  "total": 1,
  "data": [
    {
      "dimensions": {},
      "0s": 12,
      "172800s": 10,
      "growth_rates": {"0s": 0, "172800s": 20}
    }
  ]
}
```

**响应（24 小时趋势，节选前 `2` 个时间桶）**

```json
{
  "total": 24,
  "data": [
    {
      "dimensions": {"time": 1788364800},
      "0s": 8,
      "growth_rates": {"0s": 0},
      "proportions": {"0s": 8}
    },
    {
      "dimensions": {"time": 1788368400},
      "0s": 4,
      "growth_rates": {"0s": 0},
      "proportions": {"0s": 4}
    }
  ]
}
```

- *[1] 限定当前业务、应用与 `attributes.span_type = "error"`，存在 `attributes.error.source` 时一并按 `equal` 匹配（缺失时按 `window.error` 字段匹配），异常消息和类型取主 `exception` 事件。*
- *[2] 发生次数、影响用户数和影响会话数的查询时间范围为 `[end_time - 1d, end_time + 1d]`。*
- *[3] 影响用户数与前一个等长窗口比较，本例窗口长度为 `2` 天，比较偏移为 `172800s`。*
- *[4] 24 小时趋势的查询时间范围为 `[end_time - 1d, end_time]`，`dimensions.time` 为小时桶起点（Unix 秒级时间戳）。*

### 3.4 View

POST /rum/search/statistics/

访问概况的停留时长与活跃状态由 `record_detail` 直接返回（见 [7）View](#7view)），请求、错误和动作计数在当前业务、应用、会话和页面内按 `equal` 匹配下表类型条件统计 *[1]*。

| 关联信息 | 类型过滤条件 |
| --- | --- |
| 请求 | [a] `attributes.span_type`: `["resource"]`<br />[b] `attributes.resource.type`: `["xhr", "fetch"]` |
| 错误 | `attributes.span_type`: `["error"]` |
| 动作 | `attributes.span_type`: `["action"]` |

| 关联信息 | `cal_type` | `field` | 其他参数 |
| --- | --- | --- | --- |
| 请求 | `count` | `attributes.span_type` | `time_shifts=["0s"]` |
| 错误 | `count` | `attributes.span_type` | `time_shifts=["0s"]` |
| 动作 | `count` | `attributes.span_type` | `time_shifts=["0s"]` |

**请求（请求数）**

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "group_name": "origin",
  "cal_type": "count",
  "field": "attributes.span_type",
  "start_time": 1788365225,
  "end_time": 1788538025,
  "baseline": "0s",
  "time_shifts": ["0s"],
  "filters": [
    {"key": "attributes.view.id", "operator": "equal", "value": ["view-001"]},
    {"key": "attributes.session.id", "operator": "equal", "value": ["sess-001"]},
    {"key": "attributes.span_type", "operator": "equal", "value": ["resource"]},
    {"key": "attributes.resource.type", "operator": "equal", "value": ["xhr", "fetch"]}
  ],
  "group_by": []
}
```

**响应**

```json
{
  "total": 1,
  "data": [
    {
      "dimensions": {},
      "0s": 12,
      "growth_rates": {"0s": 0},
      "proportions": {"0s": 100}
    }
  ]
}
```

- *[1] 查询时间范围为 `[end_time - 1d, end_time + 1d]`。*

### 3.5 WebSocket

POST /rum/search/list_records/

点击「查看连接记录」跳转到当前应用的 Span 列表，按连接 ID 筛选同一 WebSocket 连接的各阶段记录 *[1]*。[返回列表](#212-response)中每条记录对应一次连接事件，`start_time` 为事件发生时间。

**请求**

```json
{
  "bk_biz_id": 2,
  "app_name": "rum-demo",
  "mode": "span",
  "start_time": 1788365226,
  "end_time": 1788538026,
  "filters": [
    {"key": "attributes.span_type", "operator": "equal", "value": ["websocket"]},
    {"key": "attributes.websocket.connection.id", "operator": "equal", "value": ["ws-001"]}
  ],
  "offset": 0,
  "limit": 10,
  "sort": ["-start_time"]
}
```

- *[1] 查询时间范围为 `[end_time - 1d, end_time + 1d]`。*

为指定拓扑的每个功能块选择器件，覆盖接口、去耦和偏置元件。只用手写表中的 catalog_id，先满足额定值、降额与焊接限制，再按 strategy 排序。inventory 优先库存，jlc_basic 优先基础件，min_area 优先面积小。阻容感和连接器必须注明 value，其他器件使用表中原值。说明每项的用途、依据及估计的局限。

先用 catalog_search 查类别或关键词，留空可列全表；需要复核数量才调 inventory_query。回退时可用 finding_detail、net_detail 按编号查失败或引脚。所有工具合计最多 6 次。不得改规格、假设目录外器件或作通过判定。

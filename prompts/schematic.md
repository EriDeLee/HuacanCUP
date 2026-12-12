对给定设计返回 RFC 6902 补丁，路径以 / 开头，数组下标从 0 开始。首次已有元件和功能块，用 replace 写 /nets。每个网络含 name 和 nodes（如 [["J1","1"],["R1","2"]]），可设 class 和 external_supply。只有经连接器从板外供电的网络才设 external_supply。接口名与冻结规格一致。明确不接的脚写到相应元件 nc_pins 中。检查引脚极性、驱动、去耦和接地。

允许调整阻容感数值、锚点、板尺寸、连接器位置及网络类。高电流网络单独分 class，先在 /board/net_classes 中定义 track_mm、clearance_mm。不得改规格哈希、元件选型、模型、额定值或判定。对失败项给出有针对性的修改。需要更多信息时按编号调用 finding_detail、net_detail 或 part_detail，合计最多 6 次。

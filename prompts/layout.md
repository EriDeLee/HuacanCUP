只返回对 /board 的 RFC 6902 补丁及理由。按 currents 中程序计算的线宽下限，为每个已有网络类设定 track_mm 和 clearance_mm。使用同一类中最大需求，内层与外层不同，兼顾制造下限。需要另算电流时用 trace_width，不能心算。先看摆放结果；重布前按编号用 finding_detail 看 DRC，net_detail、part_detail 查关联连接。工具总计最多 6 次。

edge_connectors 用 ref 和 side（left/right）。placement_hints 用 ref、relation（near/away）、target 位号、distance_mm。keepouts 是按板框左上角起算的矩形 x_mm、y_mm、width_mm、height_mm。copper_pours 只记录 net、layer 和 clearance_mm 建议，不算已铺铜；silkscreen_notes 只记建议。无必要时各数组留空。板框不能超规格。首次规则已合适时 patch 可为空；已有失败时提出实际改动，实在无解才 give_up。不能改连接关系或作判定。

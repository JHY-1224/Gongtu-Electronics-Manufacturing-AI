# 工厂班次资料与只读复核

由目标工厂提供获准使用的班次导出，存放在独立目录。保留原件和导出回执。所有账号、工厂、产线、工单与产品标识可以一致地脱敏。现场接口仍由工厂既有身份和权限管理。

## shift.json 字段

- `data_origin` 填 `factory_export`，工程演练填 `synthetic`。`authorization_ref` 填数据使用授权记录编号，`factory_id` 填工厂代号。`since` 和 `until` 为含时区的 ISO 8601 班次起止，`authorized_lines` 为产线代号数组。
- `people` 中每项有 `id`、授权产线数组 `lines` 和职责数组 `roles`。职责取 `operator`、`reviewer`、`quality`、`release`。从实际账号授权台账或受控导出中取得这些关系。
- `boards` 中每项有 `factory_id`、`line_id`、`work_order_id`、`product_sn`、`board_id` 和依据已批准工艺路线计算的 `required_stages`，例如 `SPI`、`AOI`、`AXI`、`ICT`、`FCT` 中适用的工序。
- `events` 逐项提供完整单板身份、唯一 `id`、`kind`、含时区的 `time` 和账号代号 `actor`。检测事件提供 `stage`。AOI／AXI 还需原件相对 `path` 和 `sha256`，一起置于 `original` 对象。
- `review` 的 `ref` 指向同板在先检测，`retest` 的 `ref` 指向同板在先返修，并提供 `result`。`release` 的 `ref` 指向同板隔离 `hold`，`retest_ref` 指向同板在隔离后、放行前通过的复测。跨线拒绝记录采用 `access_denied`，提供受限账号代号和实际 `http_status` 403 或 404。

~~~sh
python -B -m scripts.factory_shift /path/to/authorized-shift
~~~

输出为本地覆盖率、缺工序、未覆盖场景和原件校验计数。班次没有出现返修或隔离等场景时，回执会列为未覆盖，后续用获准的历史班次或目标系统的隔离验证补齐。离线校验核对导出的一致性，现场签字、实时权限、同步恢复和生产上线由实测回执另行确认。

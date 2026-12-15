# 发布资源

项目内置 `lspd-brand.png` 徽章和 `default_penal_code.json` 法条索引。索引取自《圣安地列斯州法典》，收录 464 条带编号的标题。搜索支持中英文标题、法典名称和编号。候选列表与报告均标明所属法典，以区分跨卷重复的编号。

内置的 `opening_animation.png` 随 Windows EXE 打包。每次启动都会尝试播放开屏动画，加载最多等待 10 秒。播放结束、加载超时或出错时进入表单。

软件从随 EXE 嵌入的 `institutions.json` 读取机构、部门、专用徽章和法条库。仓库中的这份清单是发布记录，更新通过 PR 审核。

- `institutions` 列出可选机构。`short` 和 `prefix` 使用 1 至 10 位大写英文字母或数字。每个机构的 `departments` 至少有一个条目，首项为默认部门。
- `logo` 设为 `builtin` 时使用随包提供的徽章，留空时使用文字抬头。`library` 留空时使用随包发布的公共法条库。
- 发布专用 PNG 或法条 JSON 时，用文件的 SHA-256 加上 `.png` 或 `.json` 作为资源名。在 `resources` 中用该资源名映射文件的 Base64 内容，再让机构的 `logo` 或 `library` 指向该资源名。每项资源都须被某个机构引用。
- 新增独立配色的机构时，以简称为键更新 `institution.py` 中的配色映射。

EXE 同级的 `assets` 文件夹可用于替换开场动效。

| 文件 | 用途 |
| --- | --- |
| `assets/eosa-app.ico` | Windows 窗口标题栏、任务栏和 EXE 的内置 EOSA 图标 |
| `assets/opening_animation.png` | 可替换内置开场动效的 APNG，至少两帧 |

随清单发布的法条 JSON 可以采用以下格式。

```json
{
  "charges": [
    {"zh": "示例事件", "en": "Example Incident", "code": "RP-01"}
  ]
}
```

搜索不到匹配条目时，可输入自定义罪名后按 Enter 添加。

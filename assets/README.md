# 自备资源

项目内置 `lspd-brand.png` 徽章和 `default_penal_code.json` 法条索引。索引取自《圣安地列斯州法典》，收录 464 条带编号的标题。搜索支持中英文标题、法典名称和编号。候选列表与报告均标明所属法典，以区分跨卷重复的编号。

所有机构和部门共用内置的 EOSA 开场动画（`opening_animation.png`）。每次启动播放一次，动画 2 秒，定格 1 秒，再进入机构与部门选择页。切换部门不会重播。Windows EXE 不读取外部同名动画。加载超过 10 秒或出错时跳过动画。

如需自定义，可在源码目录或 EXE 同级的 `assets` 文件夹放置以下有权使用的文件。

| 文件 | 用途 |
| --- | --- |
| `assets/seal.png` | 报告徽章和水印 |
| `assets/seal_128.png` | 界面徽章，缺省时尝试读取 `seal.png` |
| `assets/app.ico` | Windows 窗口和打包图标 |
| `assets/penal_code.json` | 罪名搜索、联想和多选 |

`penal_code.json` 也可直接放在程序或 EXE 的同级目录以优先加载。重新启动后，自备库会替换内置库。以下条目用于演示文件格式。

```json
{
  "charges": [
    {"zh": "示例事件", "en": "Example Incident", "code": "RP-01"}
  ]
}
```

搜索不到匹配条目时，可输入自定义罪名后按 Enter 添加。

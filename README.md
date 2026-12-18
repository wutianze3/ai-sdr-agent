# AI SDR Agent

从销售通话转写生成 15 个 SQL（Sales Qualified Lead，销售合格线索）字段。审核人可以查看企业候选和意向依据，修正并导出线索。

**Python 3.12 · Streamlit · SQLite · Pydantic**　｜　[设计文档](docs/design.md)　｜　[演示步骤](docs/demo_script.md)

| 想体验什么 | 启动文件 | 所需配置 |
|---|---|---|
| 演示企业还原、评分、审核和导出 | `demo.py` | 安装依赖后可离线运行 |
| 分析自己的转写文本 | `main.py` | OpenAI 兼容的文本模型 |
| 处理授权录音 | `main.py` → 真实录音 | 云端 fun-asr 或本地语音模型，后续抽取需文本模型 |

## 1. 获取代码

```bash
git clone https://github.com/wutianze3/ai-sdr-agent.git
cd ai-sdr-agent
```

也可在 GitHub 点 **Code → Download ZIP**，解压后进入含 `demo.py` 的目录。

## 2. 启动本地演示
使用 Python 3.12，在解压目录打开终端。首次安装依赖需要网络。演示无需密钥，采用构造对话、固定抽取结果与公开资料快照。证据校验、匹配、评分、审核及导出在本地执行。请勿将本机地址当作公网链接。

Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run demo.py --server.address 127.0.0.1 --server.port 8526 --theme.base light --theme.primaryColor "#00695C" --client.toolbarMode minimal
```

macOS / Linux

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m streamlit run demo.py --server.address 127.0.0.1 --server.port 8526
```

浏览器访问 http://127.0.0.1:8526 。进入「分析通话」运行固定示例，转到「人工审核」修改并确认，在「导出」选择已审核并下载 XLSX、JSON 或 CSV。重复提交可以查看已有记录。演示库 demo.sqlite3 独立保存，请勿向演示环境导入客户资料。

### 三分钟验收

1. 选择「高意向 · 企业简称」，试听合成对话，点击「运行固定示例并保存」。查看 8/10 的原话依据，再与「低意向 · 客户明确否定」对比。
2. 分别运行「同音错字」和「简称还原」。兔宝保保留近音疑点，兔宝宝结合德清和制造业匹配到德华兔宝宝装饰新材股份有限公司。公开快照只覆盖少量上市主体。
3. 在「人工审核」中选兔宝保，修改称呼并填写原因，点击「保存并确认」。在已审核列表中勾选「只看未核实企业」，应仍能看到该条记录。
4. 导出范围选择「已审核」，核对行数和修正后的名称。也可批量确认或订正意向。

## 3. 使用自己的数据

在仓库根目录复制配置模板并编辑。请勿把密钥写入源码。

```dotenv
API_KEY=
BASE_URL=
MODEL=qwen3.8-flash
```

Windows PowerShell

```powershell
Copy-Item .env.example .env
notepad .env
.\.venv\Scripts\python.exe -m streamlit run main.py --server.address 127.0.0.1 --server.port 8501
```

macOS / Linux 在激活环境后执行 `cp .env.example .env`，编辑后运行 `python -m streamlit run main.py --server.address 127.0.0.1 --server.port 8501`。已有配置时跳过复制。

在 http://127.0.0.1:8501 选择「分析通话」→「真实模型 API」→「测试模型连接」。粘贴按角色分行的转写后，点击「分析并保存」。可使用以下构造文本试运行。

```text
销售：您现在使用设计软件遇到了什么问题？
客户：我们做全屋定制，改完图要重新算料，太慢了。
客户：我想下周试用，你把报价也发给我吧。
```

询价不能直接作为预算金额。实际输出取决于配置的模型和证据校验。

### 模型与费用
复制 .env.example 为 .env，填写服务商提供的 API_KEY、同地域 OpenAI 兼容 BASE_URL 和已开通的 MODEL。使用 Chat Completions，模型需支持 JSON 输出和关闭思考模式。真实分析将转写发给配置的服务并可能计费，仅使用授权文本。企业检索的商业凭据按模板选填，未配置时不能证明普通门店的登记主体。语音为辅助流程，演示无需下载语音模型。

### 真实录音（可选）

云端转写要求北京百炼地址、对应密钥、fun-asr 和临时文件权限，其他文本模型网关无法直接用于该步骤。首次云端处理会上传所选录音并产生费用。

真实录音流程使用 main.py。将授权录音放在 data/audio/ 或设置 AUDIO_DIR。打开「真实录音」，也可以在本机地址末尾添加 ?recording=1 跳到列表第一条。编号按文件排序。选择 fun-asr 全通话，已有缓存时直接加载，未缓存时先确认页面费用再点云端转写。可生成角色初判、保存校对稿、测试模型连接并提交 SQL 分析。角色初判和文本分析分别计费。历史结果含修订时以页面标注为准。交付包不包含真实通话和客户数据库。

业务线索编号与录音序号独立。存在本地评测文件时按音频 SHA-256 匹配已确认的人工参考与历史预测。参考标注不会自动改写业务 SQL，旧版分析有版本提示。


## 4. 测试和常见问题

- 找不到模块时，核对安装与运行是否使用同一虚拟环境。
- 端口冲突时修改 --server.port 并使用对应地址。停止服务按 Ctrl+C。
- 401 或 403 时核对密钥权限和地域，404 时核对模型及接口根地址。超时先检查代理、网络与证书，勿关闭 TLS 校验。配置变更后重启。模型失败不会自动返回示例。
- 运行离线单测可在新的解压目录执行 `python -m unittest discover`。


Windows 未激活虚拟环境时使用 `.\.venv\Scripts\python.exe -m unittest discover`。功能回归测试不衡量真实通话的识别准确率。

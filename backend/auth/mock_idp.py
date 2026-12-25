import html
import json
from urllib.parse import urlencode

from .schema import DepartmentItem

_PRESETS = [
    {
        "label": "张三 · 人事部（在职）",
        "desc": "首次登录自动建号并归属人事部",
        "subject": "emp-9001",
        "username": "zhangsan",
        "display_name": "张三",
        "department_id": "hr",
        "is_active": True,
    },
    {
        "label": "张三 · 调岗至财务部",
        "desc": "复用同一外部标识，自动切换部门并回收原部门专员角色",
        "subject": "emp-9001",
        "username": "zhangsan",
        "display_name": "张三（财务）",
        "department_id": "finance",
        "is_active": True,
    },
    {
        "label": "张三 · 已离职停用",
        "desc": "拒绝登录并立即吊销既有会话，回跳登录页提示",
        "subject": "emp-9001",
        "username": "zhangsan",
        "display_name": "张三（已离职）",
        "department_id": "finance",
        "is_active": False,
    },
    {
        "label": "李四 · 通用员工（无专属部门）",
        "desc": "仅访问公共制度知识库",
        "subject": "emp-9002",
        "username": "lisi",
        "display_name": "李四",
        "department_id": "",
        "is_active": True,
        "role": "",
    },
    {
        "label": "系统管理员 · Admin（SSO）",
        "desc": "具备系统管理员权限（成员管理与角色授权）",
        "subject": "emp-admin-001",
        "username": "sso_admin",
        "display_name": "系统管理员（SSO）",
        "department_id": "",
        "is_active": True,
        "role": "system_admin",
    },
]


def render_mock_idp_page(
    *,
    state: str,
    departments: list[DepartmentItem],
    error_message: str = "",
) -> str:
    esc_state = html.escape(state, quote=True)
    cancel_url = "/api/v1/auth/sso/callback?" + urlencode(
        {"error": "access_denied", "state": state}
    )
    esc_cancel = html.escape(cancel_url, quote=True)

    dept_options = ['<option value="">无所属部门（仅公共知识库）</option>']
    for dept in departments:
        did = html.escape(dept.department_id, quote=True)
        name = html.escape(dept.name)
        selected = " selected" if dept.department_id == "hr" else ""
        dept_options.append(f'<option value="{did}"{selected}>{name} ({did})</option>')

    preset_buttons = []
    for idx, preset in enumerate(_PRESETS):
        label = html.escape(str(preset["label"]))
        desc = html.escape(str(preset["desc"]))
        active_cls = " preset-active" if idx == 0 else ""
        preset_buttons.append(
            f'<button type="button" class="preset{active_cls}" data-idx="{idx}">'
            f"<strong>{label}</strong><span>{desc}</span></button>"
        )

    presets_json = json.dumps(_PRESETS, ensure_ascii=False).replace("</", "<\\/")
    error_html = (
        f'<div class="err" role="alert">{html.escape(error_message)}</div>' if error_message else ""
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>模拟企业统一身份认证 · Mock IdP</title>
  <style>
    :root {{
      --bg: #f3f7f5;
      --card: #ffffff;
      --ink: #162420;
      --muted: #5a6d66;
      --line: #d8e5df;
      --accent: #0d5148;
      --accent-hover: #0a3f38;
      --soft: #eaf5f0;
      --danger: #b42318;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      background: radial-gradient(circle at top right, #d9efe6 0%, var(--bg) 52%);
      color: var(--ink);
      display: grid;
      place-items: center;
      padding: 24px 16px;
    }}
    .card {{
      width: 100%;
      max-width: 680px;
      background: var(--card);
      border: 1px solid var(--line);
      border-radius: 16px;
      box-shadow: 0 18px 40px rgba(13, 81, 72, 0.08);
      overflow: hidden;
    }}
    .head {{
      background: linear-gradient(120deg, #0d5148, #1e7c68);
      color: #fff;
      padding: 22px 26px;
    }}
    .badge {{
      display: inline-block;
      font-size: 12px;
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.16);
      margin-bottom: 10px;
    }}
    .head h1 {{
      margin: 0;
      font-size: 20px;
      font-weight: 600;
    }}
    .head p {{
      margin: 6px 0 0;
      font-size: 13px;
      opacity: 0.88;
    }}
    .body {{
      padding: 22px 26px 26px;
    }}
    .section-title {{
      font-size: 13px;
      font-weight: 600;
      color: var(--muted);
      margin: 0 0 10px;
    }}
    .presets {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 20px;
    }}
    @media (max-width: 600px) {{
      .presets {{ grid-template-columns: 1fr; }}
    }}
    .preset {{
      text-align: left;
      border: 1px solid var(--line);
      background: #fbfdfc;
      border-radius: 10px;
      padding: 10px 12px;
      cursor: pointer;
      transition: border-color 0.15s, background 0.15s;
    }}
    .preset:hover {{
      border-color: var(--accent);
      background: var(--soft);
    }}
    .preset-active {{
      border-color: var(--accent);
      background: var(--soft);
      box-shadow: inset 0 0 0 1px var(--accent);
    }}
    .preset strong {{
      display: block;
      font-size: 13px;
      color: var(--ink);
    }}
    .preset span {{
      display: block;
      font-size: 12px;
      color: var(--muted);
      margin-top: 3px;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 14px;
    }}
    @media (max-width: 600px) {{
      .grid {{ grid-template-columns: 1fr; }}
    }}
    label {{
      display: block;
      font-size: 13px;
      font-weight: 500;
      margin-bottom: 6px;
    }}
    input, select {{
      width: 100%;
      height: 38px;
      padding: 0 11px;
      border: 1px solid var(--line);
      border-radius: 8px;
      font-size: 14px;
      color: var(--ink);
      background: #fff;
    }}
    input:focus, select:focus {{
      outline: none;
      border-color: var(--accent);
      box-shadow: 0 0 0 3px rgba(13, 81, 72, 0.12);
    }}
    .err {{
      margin: 0 0 14px;
      padding: 10px 12px;
      border-radius: 8px;
      background: #fef3f2;
      color: var(--danger);
      font-size: 13px;
      border: 1px solid #fecdca;
    }}
    .actions {{
      display: flex;
      gap: 12px;
      margin-top: 22px;
      align-items: center;
    }}
    .btn-primary {{
      flex: 1;
      height: 42px;
      border: none;
      border-radius: 10px;
      background: var(--accent);
      color: #fff;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
    }}
    .btn-primary:hover {{
      background: var(--accent-hover);
    }}
    .btn-cancel {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      height: 42px;
      padding: 0 18px;
      border-radius: 10px;
      border: 1px solid var(--line);
      color: var(--muted);
      text-decoration: none;
      font-size: 14px;
      background: #fff;
    }}
    .btn-cancel:hover {{
      border-color: var(--muted);
      color: var(--ink);
    }}
  </style>
</head>
<body>
  <main class="card">
    <header class="head">
      <div class="badge">本地模拟企业门禁 · Mock IdP</div>
      <h1>模拟企业统一身份认证</h1>
      <p>选择快捷员工或自定义身份声明，确认后将签发一次性授权码并回调知页完成 SSO 登录。</p>
    </header>
    <div class="body">
      {error_html}
      <p class="section-title">快捷场景</p>
      <div class="presets">
        {"".join(preset_buttons)}
      </div>
      <form method="post" action="/api/v1/auth/sso/mock/authorize">
        <input type="hidden" name="state" value="{esc_state}" />
        <div class="grid">
          <div>
            <label for="subject">外部身份标识（subject）</label>
            <input id="subject" name="subject" required maxlength="128" value="emp-9001" />
          </div>
          <div>
            <label for="username">企业账号（username）</label>
            <input id="username" name="username" required maxlength="64" value="zhangsan" />
          </div>
          <div>
            <label for="display_name">员工姓名（display_name）</label>
            <input id="display_name" name="display_name" required maxlength="128" value="张三" />
          </div>
          <div>
            <label for="department_id">所属部门（department_id）</label>
            <select id="department_id" name="department_id">
              {"".join(dept_options)}
            </select>
          </div>
          <div>
            <label for="is_active">在职状态（is_active）</label>
            <select id="is_active" name="is_active">
              <option value="true" selected>在职（active）</option>
              <option value="false">停用 / 离职（disabled）</option>
            </select>
          </div>
          <div>
            <label for="role">身份角色（role）</label>
            <select id="role" name="role">
              <option value="" selected>普通员工（默认）</option>
              <option value="system_admin">系统管理员（system_admin）</option>
            </select>
          </div>
        </div>
        <div class="actions">
          <button type="submit" name="action" value="approve" class="btn-primary">授权并登录知页</button>
          <a class="btn-cancel" href="{esc_cancel}">取消授权</a>
        </div>
      </form>
    </div>
  </main>
  <script>
    const PRESETS = {presets_json};
    const buttons = document.querySelectorAll(".preset");
    buttons.forEach((btn) => {{
      btn.addEventListener("click", () => {{
        const p = PRESETS[Number(btn.dataset.idx)];
        if (!p) return;
        document.getElementById("subject").value = p.subject;
        document.getElementById("username").value = p.username;
        document.getElementById("display_name").value = p.display_name;
        document.getElementById("department_id").value = p.department_id;
        document.getElementById("is_active").value = p.is_active ? "true" : "false";
        document.getElementById("role").value = p.role || "";
        buttons.forEach((b) => b.classList.remove("preset-active"));
        btn.classList.add("preset-active");
      }});
    }});
  </script>
</body>
</html>
"""

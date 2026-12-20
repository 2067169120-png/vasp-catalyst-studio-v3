"""可选对话、论文抽取和写作辅助。"""
from __future__ import annotations

import os


class Assistant:
    """可选对话、论文抽取和写作辅助。"""
    # ── MatClaw 式对话助手（Python 原生、安全附件、限定本地工具） ───────────
    def ai_chat_sessions(self):
        try:
            return {'ok': True, 'sessions': self._chat().list_sessions(), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'sessions': [], 'error': str(e)}

    def ai_chat_new(self, title=''):
        try:
            session = self._chat().create_session(str(title or '').strip() or None)
            return {'ok': True, 'session': session, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'session': None, 'error': str(e)}

    def ai_chat_history(self, session_id):
        try:
            chat = self._chat()
            return {
                'ok': True,
                'messages': chat.history(str(session_id or ''), include_previews=False),
                'attachments': chat.list_attachments(
                    str(session_id or ''), include_previews=False),
                'error': None,
            }
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'messages': [], 'attachments': [], 'error': str(e)}

    def ai_chat_attach(self, session_id, paths):
        """把用户明确选择的本地文件复制进会话隔离区；源路径不进数据库/模型。"""
        try:
            values = paths if isinstance(paths, (list, tuple)) else [paths]
            values = [str(path or '').strip() for path in values if str(path or '').strip()]
            if not values:
                return {'ok': False, 'attachments': [], 'error': '未选择附件'}
            if len(values) > 10:
                return {'ok': False, 'attachments': [],
                        'error': '一次最多导入 10 个附件，请分批选择'}
            chat = self._chat()
            attached, rejected = [], []
            for path in values:
                try:
                    attached.append(chat.attach(str(session_id or ''), path))
                except Exception as exc:                 # noqa: BLE001 单文件失败需如实返回部分成功
                    rejected.append({
                        'name': os.path.basename(path) or path,
                        'error': str(exc),
                    })
            if rejected:
                detail = '；'.join(
                    f'{item["name"]}: {item["error"]}' for item in rejected)
                return {
                    'ok': False,
                    'attachments': attached,
                    'rejected': rejected,
                    'error': ('部分附件导入失败；已成功导入的文件仍保留：' + detail
                              if attached else '附件导入失败：' + detail),
                }
            return {'ok': True, 'attachments': attached, 'rejected': [], 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'attachments': [], 'rejected': [], 'error': str(e)}

    def _chat_project_status_text(self, query=''):
        status = self.pipeline_status()
        if not status.get('ok'):
            return '项目状态读取失败：' + str(status.get('error') or '未知错误')
        projects = list(status.get('projects') or [])
        needle = str(query or '').strip()
        if needle:
            key = os.path.normcase(os.path.abspath(os.path.normpath(needle)))
            projects = [
                item for item in projects
                if str(item.get('name') or '').casefold() == needle.casefold()
                or os.path.normcase(os.path.abspath(
                    os.path.normpath(str(item.get('path') or '')))) == key
            ]
        if not projects:
            return ('没有找到匹配的吸附能项目。用法：/status，或 '
                    '/status 项目名（也可粘贴 project.yaml 路径）。')
        stage_names = {
            'generate': '待生成', 'submit': '待提交', 'monitor': '监控中',
            'recover': '自动续算', 'analysis': '结果分析', 'report_done': '报告完成',
        }
        runtime = self.pipeline_runtime_status()
        state = runtime.get('state') if runtime.get('ok') else {}
        if isinstance(state, dict):
            if state.get('last_error'):
                supervisor = '后台主管异常：' + str(state['last_error'])
            elif state.get('enabled') is False or state.get('paused'):
                supervisor = '后台主管：已暂停'
            elif state.get('tick_running'):
                supervisor = '后台主管：正在检查'
            elif state.get('running'):
                supervisor = '后台主管：运行中'
            else:
                supervisor = '后台主管：尚未启动'
            if state.get('next_check'):
                supervisor += f'；下次检查 {state["next_check"]}'
            if state.get('last_finished'):
                supervisor += f'；上次完成 {state["last_finished"]}'
        else:
            supervisor = '后台主管状态不可用'
        lines = [supervisor, '当前项目状态：']
        for item in projects:
            round_text = (f'，续算 {item.get("recover_round", 0)}/3'
                          if item.get('stage') == 'recover' else '')
            flag = '，需要人工处理' if item.get('needs_human') else ''
            report_note = str(item.get('report_reason') or '').strip()
            extra = f'；报告：{report_note}' if report_note else ''
            lines.append(
                f'- {item.get("name") or "(未命名)"}：'
                f'{stage_names.get(item.get("stage"), item.get("stage"))}，'
                f'{item.get("done", 0)}/{item.get("total", 0)} DONE'
                f'{round_text}{flag}{extra}')
        return '\n'.join(lines)

    def _chat_project_report_text(self, query=''):
        needle = str(query or '').strip()
        matches = []
        for path in self._adsorption.list_projects():
            proj = self._load_project_for_path(path)
            if proj is None:
                continue
            if (not needle or str(proj.get('name') or '').casefold() == needle.casefold()
                    or os.path.normcase(os.path.abspath(os.path.normpath(str(path))))
                    == os.path.normcase(os.path.abspath(os.path.normpath(needle)))):
                matches.append((path, proj))
        if not needle:
            return '请指定项目：/report 项目名（或 project.yaml 路径）。'
        if len(matches) != 1:
            return '没有找到唯一匹配的项目，请使用完整项目名或 project.yaml 路径。'
        path, proj = matches[0]
        root = str(proj.get('root') or os.path.dirname(str(path)))
        name = str(proj.get('name') or 'project')
        summary = self._adsorption.delta_e_rows(proj)
        final, reason = self._final_report_gate(proj, summary)
        report_dir = os.path.join(root, 'report')
        suffix = 'report' if final else 'diagnostic'
        try:
            report_formats = self._available_report_formats()
        except Exception as exc:                          # noqa: BLE001
            return '报告尚未生成：' + str(exc)
        result = self._proj_report_bundle_for_path(
            path, report_dir, report_formats, final=True,
            stem=f'{name}_{suffix}')
        if not result.get('ok'):
            return '报告尚未生成：' + str(result.get('error') or '未知错误')
        raw_files = result.get('files') or {}
        files = (list(raw_files.values()) if isinstance(raw_files, dict)
                 else list(raw_files))
        actual_kind = str(
            result.get('scientific_status') or result.get('kind') or ''
        ).strip().lower()
        actual_reason = str(result.get('gate_reason') or reason or '')
        heading = ('最终报告已生成：' if actual_kind == 'final' else
                   f'诊断报告已生成（未标记为最终报告：{actual_reason}）：')
        return heading + '\n' + '\n'.join(f'- {item}' for item in files if item)

    def ai_chat_send(self, session_id, text, attachment_ids=None):
        """发送对话；/status 和 /report 走本地确定性工具，其余受联网开关约束。"""
        try:
            message = str(text or '').strip()
            if not message:
                return {'ok': False, 'result': None, 'error': '消息不能为空'}
            command, _, argument = message.partition(' ')
            command = command.casefold()
            chat = self._chat()
            if command == '/help':
                reply = (
                    '可用命令：\n'
                    '/status [项目名] — 查看项目、续算轮次和报告状态\n'
                    '/report 项目名 — 在本地生成最终 HTML、Word 与 PDF 报告\n'
                    '/stop — 只停止当前 AI 回复，不会取消任何集群作业\n\n'
                    '普通消息可明确勾选附件后发送；未勾选的本地文件不会提供给模型。'
                )
                result = chat.local_reply(str(session_id or ''), message, reply)
            elif command == '/status':
                result = chat.local_reply(
                    str(session_id or ''), message,
                    self._chat_project_status_text(argument))
            elif command == '/report':
                result = chat.local_reply(
                    str(session_id or ''), message,
                    self._chat_project_report_text(argument))
            elif command == '/stop' and argument.strip():
                result = chat.local_reply(
                    str(session_id or ''), message,
                    '/stop 不接受附加文本。请单独输入 /stop；它只停止 AI 回复，'
                    '不会取消任何集群作业。')
            elif command.startswith('/') and command != '/stop':
                result = chat.local_reply(
                    str(session_id or ''), message,
                    '未知命令。输入 /help 查看可用命令；本助手不提供 shell 或任意集群操作。')
            else:
                if command != '/stop':
                    cfg = self._config.load_config()
                    llm = cfg.get('llm') if isinstance(cfg, dict) else {}
                    if not isinstance(llm, dict) or not llm.get('allow_external'):
                        return {
                            'ok': False, 'result': None,
                            'error': ('联网对话默认关闭。请在设置页配置模型并开启'
                                      '“允许将项目数据发送到外部 LLM”；/status、'
                                      '/report 和 /help 仍可离线使用。'),
                        }
                result = chat.send(
                    str(session_id or ''), message,
                    attachment_ids=list(attachment_ids or []))
            return {'ok': True, 'result': result, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'result': None, 'error': str(e)}

    def ai_chat_outbound_preview(self, session_id, text, attachment_ids=None):
        """Read-only disclosure of the exact chat payload before external send."""
        try:
            message = str(text or '').strip()
            if not message:
                return {'ok': False, 'preview': None, 'error': '消息不能为空'}
            command = message.partition(' ')[0].casefold()
            if command.startswith('/'):
                return {
                    'ok': False, 'preview': None,
                    'error': '本地命令不会发送到外部模型，不需要外部数据预览',
                }
            cfg = self._config.load_config()
            llm = cfg.get('llm') if isinstance(cfg, dict) else {}
            if not isinstance(llm, dict) or not llm.get('allow_external'):
                return {
                    'ok': False, 'preview': None,
                    'error': '联网对话未开启；当前不会向外部模型发送数据',
                }
            preview = self._chat().outbound_preview(
                str(session_id or ''), message,
                attachment_ids=list(attachment_ids or []),
            )
            return {'ok': True, 'preview': preview, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'preview': None, 'error': str(e)}

    def ai_chat_stop(self, session_id):
        try:
            result = self._chat().stop(str(session_id or ''))
            return {'ok': True, 'result': result, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'result': None, 'error': str(e)}

    # ── AI 助手:论文 → 规格表 → 计划 → 实例化(转发 ai_paper) ─────────────────
    def ai_extract(self, source, transport=None):
        """论文/文本 → 可编辑规格表(LLM 只抽文本 + 每格带出处;allow_external 门在引擎内)。

        返回 {'ok','spec','issues','error'};transport 沿用 ai_analysis(测试注入假件离线可测)。
        """
        try:
            res = self._aip().extract_spec(source, transport=transport)
            return {'ok': bool(res.get('ok')), 'spec': res.get('spec'),
                    'issues': list(res.get('issues') or []),
                    'error': res.get('error')}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'spec': None, 'issues': [], 'error': str(e)}

    def ai_plan(self, spec):
        """规格表 → 实例化计划(纯计划对象,不落盘)→ {'ok','plan','jobs_estimate','est_core_hours'}。

        est_core_hours 经 dry-run instantiate 取机时预算闸估值(不写盘);warnings 透传计划告警。
        """
        try:
            res = self._aip().plan_campaign(spec)
            plan = res.get('plan') or {}
            est = None
            try:
                dry = self._aip().instantiate(plan, '(dry-run)', dry_run=True)
                est = ((dry.get('gates') or {}).get('budget') or {}).get(
                    'estimated_core_hours')
            except Exception:                             # noqa: BLE001 估值失败不挡计划
                est = None
            return {'ok': bool(res.get('ok')), 'plan': plan,
                    'jobs_estimate': plan.get('jobs_estimate'),
                    'est_core_hours': est,
                    'warnings': list(plan.get('warnings') or []), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'plan': None, 'jobs_estimate': 0,
                    'est_core_hours': None, 'warnings': [], 'error': str(e)}

    def ai_instantiate(self, plan, out_root, opts=None):
        """计划 → campaign(门禁序列:机时闸 + 单点先行 + 写盘 + 账本;全自动与交互共用)。

        opts 透传 instantiate 的 confirm_token/budget_cap_hours/dry_run 等;成功且非 dry_run 则把
        campaign 目录记入仪表盘发现表。返回 {'ok','created','campaign_dir','gates','pilot','awaiting'}。
        """
        try:
            root = (out_root or '').strip()
            if not root:
                return {'ok': False, 'created': [], 'campaign_dir': None,
                        'gates': {}, 'error': '未指定输出根目录'}
            res = self._aip().instantiate(plan, root, **dict(opts or {}))
            if res.get('campaign_dir') and not res.get('dry_run'):
                self._register_campaign_dir(res['campaign_dir'])
            return {'ok': bool(res.get('ok')), 'created': list(res.get('created') or []),
                    'campaign_dir': res.get('campaign_dir'),
                    'gates': res.get('gates') or {}, 'pilot': res.get('pilot'),
                    'awaiting': res.get('awaiting'), 'error': res.get('error')}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'created': [], 'campaign_dir': None,
                    'gates': {}, 'error': str(e)}

    # ══════════════════════════════════════════════════════════════════════════
    # 三、AI 助手三能力:数据对照 / 材料变体 / 论文草稿
    # ══════════════════════════════════════════════════════════════════════════
    def ai_extract_tables(self, source, transport=None):
        """论文正文 → 结构化文献数据表(LLM 只誊抄 + 确定性校验)→ {'ok','tables':[{label,kind,
        columns,rows:[{system,species,value_ev,page_hint}]}],'error'}。仅供对照,绝不回流计算。"""
        try:
            text = (source or '')
            if not str(text).strip():
                return {'ok': False, 'tables': [], 'error': '未提供论文文本'}
            res = self._pd().extract_data_tables(str(text), transport=transport)
            return {'ok': bool(res.get('ok')), 'tables': list(res.get('tables') or []),
                    'error': res.get('error')}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'tables': [], 'error': str(e)}

    def _project_computed(self, proj):
        """项目 → 计算侧对照集 [{system,species,quantity:'E_ads',value}](取各物种最稳 ΔE)。"""
        rows = (self._adsorption.delta_e_rows(proj) or {}).get('rows') or []
        name = str(proj.get('name') or '')
        out = []
        for r in rows:
            if r.get('is_most_stable') and r.get('delta_e') is not None:
                out.append({'system': name, 'species': r.get('species') or r.get('name'),
                            'quantity': 'E_ads', 'value': float(r['delta_e'])})
        return out

    def ai_compare(self, project_id, reference):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(n=0)
        result = self._call_with_project_bindings(
            [record],
            lambda: self._ai_compare_for_path(record['path'], reference),
            failure={'n': 0})
        return self._project_public_result(result)

    def _ai_compare_for_path(self, project_path, reference):
        """项目计算值 × 文献参考(体系×物种×量对齐)→ MAE/RMSE/最差3项/对照表(纯确定性)。

        reference 为 ai_extract_tables 的 tables(或已归一参考集)。返回 {'ok','n','mae','rmse',
        'worst','pairs','unmatched','summary','error'};无对齐项 ok=True 但 n=0 + 说明。
        """
        try:
            proj = self._load_project_for_path((project_path or '').strip())
            if proj is None:
                return {'ok': False, 'n': 0, 'error': '项目不存在或 project.yaml 已移动'}
            pd = self._pd()
            ref = reference
            if isinstance(reference, list):
                ref = pd.build_reference_dataset(reference)
            elif isinstance(reference, dict) and 'entries' not in reference:
                ref = pd.build_reference_dataset(reference.get('tables') or [])
            computed = self._project_computed(proj)
            cmp = pd.compare_with_computed(ref, computed)
            return {'ok': True, 'n': cmp.get('n', 0), 'mae': cmp.get('mae'),
                    'rmse': cmp.get('rmse'), 'worst': list(cmp.get('worst') or []),
                    'pairs': list(cmp.get('pairs') or []),
                    'unmatched': list(cmp.get('unmatched') or []),
                    'summary': cmp.get('summary_zh', ''), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'n': 0, 'error': str(e)}

    def ai_write_validation(self, project_id, reference, out=None):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(path=None, n=0)
        result = self._call_with_project_bindings(
            [record],
            lambda: self._ai_write_validation_for_path(
                record['path'], reference, out=out),
            failure={'path': None, 'n': 0})
        return self._project_public_result(result)

    def _ai_write_validation_for_path(self, project_path, reference, out=None):
        """把文献对照写成 validation.md(项目 report/ 下或指定路径)→ {'ok','path','n','error'}。"""
        try:
            proj = self._load_project_for_path((project_path or '').strip())
            if proj is None:
                return {'ok': False, 'path': None, 'error': '项目不存在或 project.yaml 已移动'}
            pd = self._pd()
            ref = reference
            if isinstance(reference, list):
                ref = pd.build_reference_dataset(reference)
            elif isinstance(reference, dict) and 'entries' not in reference:
                ref = pd.build_reference_dataset(reference.get('tables') or [])
            cmp = pd.compare_with_computed(ref, self._project_computed(proj))
            md = pd.mae_report_md(cmp)
            dest = (out or '').strip()
            if not dest:
                root = proj.get('root') or os.path.dirname((project_path or '').strip())
                rdir = os.path.join(root, 'report')
                os.makedirs(rdir, exist_ok=True)
                dest = os.path.join(rdir, 'validation.md')
            with open(dest, 'w', encoding='utf-8') as f:
                f.write(md)
            return {'ok': True, 'path': dest, 'n': cmp.get('n', 0), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'path': None, 'error': str(e)}

    def ai_variants(self, spec, budget_cap_hours=None):
        """材料变体推荐:母版规格表 → 变体列表 + 分批预算 + 可喂 sac_matrix 的矩阵谱。

        返回 {'ok','variants':[{kind,from,to,metal,template,parent,priority,rationale_zh}],
        'matrix_spec':{metals,templates},'plan':{n_jobs,estimate_hours,batches,note},'error'}。
        """
        try:
            va = self._va()
            sugg = va.suggest_variants(spec or {})
            variants = list(sugg.get('variants') or [])
            cap = None if budget_cap_hours in (None, '') else float(budget_cap_hours)
            plan = va.variant_campaign_plan(variants, budget_cap_hours=cap)
            return {'ok': True, 'variants': variants,
                    'matrix_spec': sugg.get('matrix_spec') or {'metals': [], 'templates': []},
                    'plan': plan, 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'variants': [], 'matrix_spec': {},
                    'plan': {}, 'error': str(e)}

    def ai_manuscript(self, project_id, fmt='markdown', reference=None):
        try:
            record = self._resolve_project_id(project_id)
        except Exception:                                 # noqa: BLE001 public identity seam
            return self._project_identity_failure(path=None)
        result = self._call_with_project_bindings(
            [record],
            lambda: self._ai_manuscript_for_path(
                record['path'], fmt=fmt, reference=reference),
            failure={'path': None})
        return self._project_public_result(result)

    def _ai_manuscript_for_path(
            self, project_path, fmt='markdown', reference=None):
        """生成论文骨架:Methods 全自动 + Results 逐图数据句 + 占位待补 → 诚实展示自动/占位比。

        返回 {'ok','path','md_path','docx_path','docx_available','sections','stats':{auto,
        placeholder,total,auto_ratio},'note','error'}。fmt='docx' 时缺 python-docx 降级只出 .md。
        """
        try:
            proj = self._load_project_for_path((project_path or '').strip())
            if proj is None:
                return {'ok': False, 'path': None, 'error': '项目不存在或 project.yaml 已移动'}
            comparison = None
            if reference is not None:
                cr = self._ai_compare_for_path(project_path, reference)
                if cr.get('ok') and cr.get('n'):
                    comparison = {'pairs': cr.get('pairs'), 'mae': cr.get('mae'),
                                  'rmse': cr.get('rmse'), 'n': cr.get('n'),
                                  'worst': cr.get('worst'), 'unmatched': cr.get('unmatched'),
                                  'summary_zh': cr.get('summary')}
            md = self._md()
            res = md.build_manuscript(proj, comparison=comparison,
                                      fmt=str(fmt or 'markdown'))
            stats = {}
            try:
                stats = md.draft_stats(res.get('md_path') or res.get('path'))
            except Exception:                             # noqa: BLE001 统计失败不挡产物
                stats = {}
            return {'ok': bool(res.get('ok')), 'path': res.get('path'),
                    'md_path': res.get('md_path'), 'docx_path': res.get('docx_path'),
                    'docx_available': bool(res.get('docx_available')),
                    'sections': list(res.get('sections') or []),
                    'placeholders_count': res.get('placeholders_count'),
                    'stats': stats, 'note': res.get('note'), 'error': None}
        except Exception as e:                            # noqa: BLE001
            return {'ok': False, 'path': None, 'error': str(e)}

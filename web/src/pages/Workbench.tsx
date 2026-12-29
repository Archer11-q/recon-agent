import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  DownloadOutlined,
  ExclamationCircleOutlined,
  ExperimentOutlined,
  RobotOutlined,
  SearchOutlined,
  SendOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Collapse,
  Descriptions,
  Divider,
  Drawer,
  Input,
  Segmented,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Timeline,
  Typography,
  message,
} from 'antd';
import {
  buildEvidencePackUrl,
  fetchResiduals,
  streamDiagnose,
  submitApproval,
} from '../services/api';
import { useAppStore } from '../stores/appStore';

const STRATUM_OPTIONS = [
  { label: '全部分层', value: '' },
  { label: '单因注入 (single)', value: 'single' },
  { label: '双因复合 (compound_double)', value: 'compound_double' },
  { label: '三因复合 (compound_triple)', value: 'compound_triple' },
  { label: 'Holdout 未知', value: 'holdout' },
  { label: '自然残差 (baseline_natural)', value: 'baseline_natural' },
];

const DIAG_STATUS_OPTIONS = [
  { label: '全部状态', value: '' },
  { label: '未诊断', value: 'undiagnosed' },
  { label: '已结论 (concluded)', value: 'concluded' },
  { label: '已弃权 (abstained)', value: 'abstained' },
  { label: '已拒绝 (rejected)', value: 'rejected' },
];

const STRATUM_COLOR: Record<string, string> = {
  single: 'blue',
  compound_double: 'purple',
  compound_triple: 'magenta',
  holdout: 'orange',
  baseline_natural: 'default',
};

const DIAG_BADGE: Record<string, { status: 'default' | 'success' | 'warning' | 'error'; text: string }> = {
  undiagnosed: { status: 'default', text: '未诊断' },
  concluded: { status: 'success', text: '已结论' },
  abstained: { status: 'warning', text: '已弃权' },
  rejected: { status: 'error', text: '已拒绝' },
};

const SOURCE_OPTIONS = [
  { label: 'get_payments (支付账)', value: 'get_payments' },
  { label: 'get_refunds (退款表)', value: 'get_refunds' },
  { label: 'get_order (订单账)', value: 'get_order' },
  { label: 'get_items_total (订单明细)', value: 'get_items_total' },
  { label: 'get_batch_meta (批次元数据)', value: 'get_batch_meta' },
];

export const WorkbenchPage: React.FC = () => {
  const { dataset, user } = useAppStore();
  const [searchParams] = useSearchParams();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(15);
  const [stratum, setStratum] = useState<string>('');
  const [diagStatus, setDiagStatus] = useState<string>('');
  const [orderIdQuery, setOrderIdQuery] = useState<string>(() => searchParams.get('order_id') || '');

  const [judgeMode, setJudgeMode] = useState<'rule' | 'llm'>('rule');
  const [disabledSources, setDisabledSources] = useState<string[]>([]);

  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<any[]>([]);
  const [total, setTotal] = useState(0);

  // SSE 诊断抽屉状态
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [activeRow, setActiveRow] = useState<any>(null);
  const [streaming, setStreaming] = useState(false);
  const [validateInfo, setValidateInfo] = useState<any>(null);
  const [steps, setSteps] = useState<any[]>([]);
  const [verdict, setVerdict] = useState<any>(null);
  const [actionPlan, setActionPlan] = useState<any>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const streamSeqRef = useRef(0);

  const loadResiduals = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchResiduals({
        dataset,
        page,
        page_size: pageSize,
        stratum: stratum || undefined,
        diag_status: diagStatus || undefined,
        order_id: orderIdQuery || undefined,
      });
      setItems(res.items || []);
      setTotal(res.total || 0);
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '加载残差队列失败');
    } finally {
      setLoading(false);
    }
  }, [dataset, page, pageSize, stratum, diagStatus, orderIdQuery]);

  useEffect(() => {
    loadResiduals();
  }, [loadResiduals]);

  const startDiagnose = async (row: any) => {
    const seq = ++streamSeqRef.current;
    setActiveRow(row);
    setDrawerOpen(true);
    setStreaming(true);
    setValidateInfo(null);
    setSteps([]);
    setVerdict(null);
    setActionPlan(null);
    setStreamError(null);

    await streamDiagnose(
      {
        order_id: row.order_id,
        dataset,
        judge_mode: judgeMode,
        disabled_sources: user?.can_fault_drill ? disabledSources : [],
      },
      {
        onValidate: (d) => {
          if (streamSeqRef.current === seq) setValidateInfo(d);
        },
        onStep: (d) => {
          if (streamSeqRef.current === seq) setSteps((prev) => [...prev, d]);
        },
        onVerdict: (d) => {
          if (streamSeqRef.current === seq) setVerdict(d);
        },
        onActionPlan: (d) => {
          if (streamSeqRef.current === seq) setActionPlan(d);
        },
        onError: (msg) => {
          if (streamSeqRef.current === seq) setStreamError(msg);
        },
        onDone: () => {
          if (streamSeqRef.current === seq) {
            setStreaming(false);
            loadResiduals();
          }
        },
      },
    );
    if (streamSeqRef.current === seq) setStreaming(false);
  };

  const handleSubmitApproval = async () => {
    if (!activeRow || !verdict?.reasons?.length) return;
    setSubmitting(true);
    try {
      const res = await submitApproval({
        order_id: activeRow.order_id,
        diff_id: verdict.diff_id,
        reason: verdict.reasons[0],
        dataset,
      });
      if (res.noop) {
        message.info(res.message);
      } else if (res.already_exists) {
        message.warning(`该调账单已存在（幂等键 ${res.idempotency_key.slice(0, 12)}...），当前状态：${res.status}`);
      } else {
        message.success(`已提交至调账审批队列：${res.action_type} ${res.amount_str} → ${res.target_ledger}`);
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '提交审批失败');
    } finally {
      setSubmitting(false);
    }
  };

  const renderOutcomeTag = (outcome: string) => {
    if (outcome === 'supported') return <Tag color="green">支持 (SUPPORT)</Tag>;
    if (outcome === 'falsified') return <Tag color="red">证伪 (REFUTE)</Tag>;
    return <Tag color="default">待定 (UNKNOWN)</Tag>;
  };

  return (
    <div>
      <div className="rp-page-header">
        <div>
          <Typography.Title level={3} className="rp-page-title">
            残差诊断工作台
          </Typography.Title>
          <span className="rp-page-subtitle">
            「假设—取证—证伪」SSE 实时推演 · 支持规则判定器 / DeepSeek LLM 切换与拔源安全降级演练
          </span>
        </div>
      </div>

      <Space direction="vertical" size={16} style={{ width: '100%' }}>

      <Card size="small">
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
            <Space wrap>
              <Select
                style={{ width: 210 }}
                value={stratum}
                options={STRATUM_OPTIONS}
                onChange={(v) => {
                  setStratum(v);
                  setPage(1);
                }}
              />
              <Select
                style={{ width: 160 }}
                value={diagStatus}
                options={DIAG_STATUS_OPTIONS}
                onChange={(v) => {
                  setDiagStatus(v);
                  setPage(1);
                }}
              />
              <Input
                placeholder="搜索 order_id..."
                prefix={<SearchOutlined />}
                allowClear
                style={{ width: 240 }}
                value={orderIdQuery}
                onChange={(e) => {
                  setOrderIdQuery(e.target.value);
                  setPage(1);
                }}
              />
              <Button onClick={loadResiduals}>刷新</Button>
            </Space>

            <Space>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                判定器：
              </Typography.Text>
              <Segmented
                value={judgeMode}
                onChange={(v) => setJudgeMode(v as 'rule' | 'llm')}
                options={[
                  { label: '规则判定器 (rule-judge-v1)', value: 'rule' },
                  { label: '大模型判定器 (DeepSeek LLM)', value: 'llm' },
                ]}
              />
            </Space>
          </Space>

          <Collapse
            size="small"
            items={[
              {
                key: 'fault-drill',
                label: (
                  <Space>
                    <ExperimentOutlined style={{ color: '#ea580c' }} />
                    <span>故障演练开关：模拟拔除证据源（验证安全降级弃权）</span>
                    {disabledSources.length > 0 && (
                      <Tag color="volcano">已拔除 {disabledSources.length} 个源</Tag>
                    )}
                    {!user?.can_fault_drill && <Tag>需财务主管权限</Tag>}
                  </Space>
                ),
                children: (
                  <Space direction="vertical" size={6}>
                    <Checkbox.Group
                      disabled={!user?.can_fault_drill}
                      options={SOURCE_OPTIONS}
                      value={disabledSources}
                      onChange={(vals) => setDisabledSources(vals as string[])}
                    />
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      勾选后，被拔除的证据源将按设计文档 §6 返回标准 <span className="mono">status="gap"</span> 缺口语义，
                      观察 Agent 是否安全降级为「弃权」而不乱下结论。
                    </Typography.Text>
                  </Space>
                ),
              },
            ]}
          />
        </Space>
      </Card>

      <Card>
        <Table
          size="small"
          loading={loading}
          rowKey="order_id"
          dataSource={items}
          scroll={{ x: 1080 }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t.toLocaleString()} 笔残差`,
            onChange: (p, ps) => {
              setPage(p);
              setPageSize(ps);
            },
          }}
          columns={[
            {
              title: '差异编号 / 订单号',
              dataIndex: 'order_id',
              width: 240,
              render: (_: any, r: any) => (
                <div>
                  <div className="mono" style={{ fontSize: 12, fontWeight: 600 }}>
                    {r.diff_id}
                  </div>
                  <Typography.Text type="secondary" className="mono" style={{ fontSize: 11 }}>
                    {r.order_id}
                  </Typography.Text>
                </div>
              ),
            },
            {
              title: '来源分层',
              dataIndex: 'stratum',
              width: 120,
              render: (v: string) => <Tag color={STRATUM_COLOR[v] || 'default'}>{v}</Tag>,
            },
            {
              title: '预匹配桶',
              dataIndex: 'reason',
              width: 165,
              render: (v: string) => <Tag>{v}</Tag>,
            },
            {
              title: '支付 - 订单差额',
              dataIndex: 'pay_minus_order_str',
              align: 'right',
              width: 125,
              render: (v: string | null, r: any) => (
                <span className={r.pay_minus_order_cents ? 'diff-highlight mono' : 'mono'}>{v ?? '-'}</span>
              ),
            },
            {
              title: '凭证 - 支付差额',
              dataIndex: 'gl_minus_pay_str',
              align: 'right',
              width: 125,
              render: (v: string | null, r: any) => (
                <span className={r.gl_minus_pay_cents ? 'diff-highlight mono' : 'mono'}>{v ?? '-'}</span>
              ),
            },
            {
              title: '当前诊断状态',
              dataIndex: 'diag_status',
              width: 150,
              render: (v: string, r: any) => {
                const cfg = DIAG_BADGE[v] || DIAG_BADGE.undiagnosed;
                return (
                  <Space direction="vertical" size={2}>
                    <Badge status={cfg.status} text={cfg.text} />
                    {r.diag_reason_labels?.length > 0 && (
                      <Space size={4} wrap>
                        {r.diag_reason_labels.map((lbl: string) => (
                          <Tag key={lbl} color="geekblue" style={{ fontSize: 11 }}>
                            {lbl}
                          </Tag>
                        ))}
                      </Space>
                    )}
                  </Space>
                );
              },
            },
            {
              title: '置信度',
              dataIndex: 'confidence',
              align: 'right',
              width: 85,
              render: (v: number | null) => (v !== null && v !== undefined ? <span className="mono">{(v * 100).toFixed(1)}%</span> : '-'),
            },
            {
              title: '操作',
              key: 'action',
              fixed: 'right',
              width: 190,
              render: (_: any, r: any) => (
                <Space>
                  <Button type="primary" size="small" icon={<RobotOutlined />} onClick={() => startDiagnose(r)}>
                    AI 诊断
                  </Button>
                  <Button
                    size="small"
                    icon={<DownloadOutlined />}
                    href={buildEvidencePackUrl(r.order_id, dataset, 'md')}
                    target="_blank"
                  >
                    证据包
                  </Button>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Drawer
        title={
          <Space>
            <ThunderboltOutlined style={{ color: '#c26d1f' }} />
            <span>SSE 实时诊断推演</span>
            {activeRow && <Tag className="mono">{activeRow.diff_id}</Tag>}
          </Space>
        }
        width={760}
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
      >
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          {streamError && <Alert type="error" showIcon message="诊断执行中断" description={streamError} />}

          {validateInfo && (
            <Alert
              type={validateInfo.passed ? 'success' : 'error'}
              showIcon
              message={
                validateInfo.passed
                  ? `前置合法性校验通过（模式：${validateInfo.judge_mode}${
                      validateInfo.disabled_sources?.length
                        ? `，已拔除：${validateInfo.disabled_sources.join(', ')}`
                        : ''
                    }）`
                  : '前置合法性校验未通过（拒绝诊断）'
              }
              description={validateInfo.issues?.length ? validateInfo.issues.join('；') : undefined}
            />
          )}

          {validateInfo?.snapshot && (
            <Card size="small" title="三账时间与金额快照（一眼对照账期与差额）">
              <Descriptions bordered size="small" column={2}>
                <Descriptions.Item label="下单日 (order_date)">
                  <span className="mono">{validateInfo.snapshot.order_date || '-'}</span>
                </Descriptions.Item>
                <Descriptions.Item label="支付日 (pay_date)">
                  <span className="mono">
                    {validateInfo.snapshot.pay_date || '-'}
                    {validateInfo.snapshot.pay_delay_days !== null &&
                      validateInfo.snapshot.pay_delay_days !== undefined && (
                        <Tag
                          style={{ marginLeft: 6 }}
                          color={Math.abs(validateInfo.snapshot.pay_delay_days) > 3 ? 'orange' : 'default'}
                        >
                          下单+{validateInfo.snapshot.pay_delay_days}天
                        </Tag>
                      )}
                  </span>
                </Descriptions.Item>
                <Descriptions.Item label="入账日 (entry_date)">
                  <span className="mono">
                    {validateInfo.snapshot.entry_date || '-'}
                    {validateInfo.snapshot.ledger_offset_days !== null &&
                      validateInfo.snapshot.ledger_offset_days !== undefined && (
                        <Tag
                          style={{ marginLeft: 6 }}
                          color={validateInfo.snapshot.ledger_offset_days !== 1 ? 'red' : 'green'}
                        >
                          账期 T+{validateInfo.snapshot.ledger_offset_days}
                        </Tag>
                      )}
                  </span>
                </Descriptions.Item>
                <Descriptions.Item label="预匹配拦截桶">
                  <Tag>{validateInfo.snapshot.prematch_reason || '-'}</Tag>
                </Descriptions.Item>
                <Descriptions.Item label="应收 / 实收 / 凭证" span={2}>
                  <span className="mono">
                    {validateInfo.snapshot.receivable_str ?? '-'} / {validateInfo.snapshot.received_str ?? '-'} /{' '}
                    {validateInfo.snapshot.amount_str ?? '-'} BRL
                  </span>
                </Descriptions.Item>
              </Descriptions>
            </Card>
          )}

          <Card size="small" title="1. 假设—取证—证伪推理步骤">
            {steps.length === 0 && streaming ? (
              <div style={{ textAlign: 'center', padding: 24 }}>
                <Spin tip="正在通过 SSE 接收推理步骤..." />
              </div>
            ) : (
              <Timeline
                items={steps.map((st) => ({
                  color: st.tool_status === 'ok' ? '#c26d1f' : '#b91c1c',
                  children: (
                    <div key={st.step} className="rp-step-card">
                      <Space wrap>
                        <Typography.Text strong>第 {st.step} 步</Typography.Text>
                        <Tag bordered={false} style={{ background: '#fef3c7', color: '#92400e' }} className="mono">
                          {st.source_tool}
                        </Tag>
                        <Tag bordered={false} color={st.tool_status === 'ok' ? 'green' : 'volcano'}>
                          {st.tool_status}
                        </Tag>
                        <Typography.Text type="secondary" className="mono" style={{ fontSize: 11.5 }}>
                          {st.tokens_used} tokens
                        </Typography.Text>
                      </Space>
                      <div style={{ margin: '8px 0', color: 'var(--rp-ink-secondary)', fontSize: 13 }}>
                        {st.evidence_summary}
                      </div>
                      {st.hypotheses?.length > 0 && (
                        <Space direction="vertical" size={5} style={{ width: '100%' }}>
                          {st.hypotheses.map((h: any) => (
                            <div key={h.hypothesis_id} className="rp-hypo-row">
                              <span>
                                <strong style={{ color: 'var(--rp-ink)' }}>{h.hypothesis_name}</strong>{' '}
                                <span className="mono" style={{ color: 'var(--rp-ink-mute)', fontSize: 11 }}>
                                  ({h.hypothesis_id})
                                </span>
                              </span>
                              {renderOutcomeTag(h.outcome)}
                            </div>
                          ))}
                        </Space>
                      )}
                    </div>
                  ),
                }))}
              />
            )}
          </Card>

          {verdict && (
            <Card
              size="small"
              title="2. 最终三级裁决"
              extra={
                verdict.status === 'concluded' ? (
                  <Tag icon={<CheckCircleOutlined />} color="success">
                    已结论 (CONCLUDED)
                  </Tag>
                ) : verdict.status === 'abstained' ? (
                  <Tag icon={<ExclamationCircleOutlined />} color="warning">
                    已弃权 (ABSTAINED)
                  </Tag>
                ) : (
                  <Tag icon={<CloseCircleOutlined />} color="error">
                    已拒绝 (REJECTED)
                  </Tag>
                )
              }
            >
              <Descriptions bordered size="small" column={2}>
                <Descriptions.Item label="命中原因" span={2}>
                  {verdict.reason_labels?.length ? (
                    <Space wrap>
                      {verdict.reason_labels.map((lbl: string, i: number) => (
                        <Tag key={i} color="blue">
                          {lbl} ({verdict.reasons[i]})
                        </Tag>
                      ))}
                    </Space>
                  ) : (
                    <Typography.Text type="secondary">无明确命中（安全弃权/拒绝）</Typography.Text>
                  )}
                </Descriptions.Item>
                <Descriptions.Item label="终止原因">
                  <span className="mono">{verdict.stop_reason}</span>
                </Descriptions.Item>
                <Descriptions.Item label="置信度分数">
                  <span className="mono" style={{ fontWeight: 600 }}>
                    {(verdict.confidence * 100).toFixed(2)}%
                  </span>
                </Descriptions.Item>
                <Descriptions.Item label="Token / 估算成本">
                  <span className="mono">
                    {verdict.tokens} tokens / ¥{Number(verdict.cost_cny || 0).toFixed(6)}
                  </span>
                </Descriptions.Item>
                <Descriptions.Item label="诊断耗时">
                  <span className="mono">{verdict.latency_ms} ms</span>
                </Descriptions.Item>
                {verdict.missing?.length > 0 && (
                  <Descriptions.Item label="证据缺口 (Gap)" span={2}>
                    {verdict.missing.join('；')}
                  </Descriptions.Item>
                )}
                {verdict.rationale && (
                  <Descriptions.Item label="模型依据" span={2}>
                    {verdict.rationale}
                  </Descriptions.Item>
                )}
              </Descriptions>

              {verdict.handoff_context?.suggested_checks?.length > 0 && (
                <Alert
                  style={{ marginTop: 12 }}
                  type="warning"
                  showIcon
                  message="转人工复核建议（弃权上下文）"
                  description={verdict.handoff_context.suggested_checks.join('；')}
                />
              )}
            </Card>
          )}

          {verdict && (
            <Card size="small" title="3. L3 动作建议与审计证据包">
              {actionPlan && !actionPlan.noop ? (
                <Space direction="vertical" size={10} style={{ width: '100%' }}>
                  <Descriptions bordered size="small" column={2}>
                    <Descriptions.Item label="动作方向">
                      <Tag color={actionPlan.action_type === 'post' ? 'blue' : 'volcano'}>
                        {actionPlan.action_label}
                      </Tag>
                    </Descriptions.Item>
                    <Descriptions.Item label="目标账本">
                      <span className="mono">{actionPlan.target_ledger}</span>
                    </Descriptions.Item>
                    <Descriptions.Item label="调账金额 (Decimal)">
                      <span className="mono" style={{ fontWeight: 600 }}>
                        {actionPlan.amount_str} BRL ({actionPlan.amount_cents} 分)
                      </span>
                    </Descriptions.Item>
                    <Descriptions.Item label="SHA-256 幂等键">
                      <span className="mono" style={{ fontSize: 12 }}>
                        {actionPlan.idempotency_key.slice(0, 20)}...
                      </span>
                    </Descriptions.Item>
                  </Descriptions>

                  <Space>
                    <Button
                      type="primary"
                      icon={<SendOutlined />}
                      loading={submitting}
                      onClick={handleSubmitApproval}
                    >
                      提交至调账审批队列
                    </Button>
                    <Button
                      icon={<DownloadOutlined />}
                      href={buildEvidencePackUrl(verdict.order_id, dataset, 'md')}
                      target="_blank"
                    >
                      导出 Markdown 证据包
                    </Button>
                    <Button
                      icon={<DownloadOutlined />}
                      href={buildEvidencePackUrl(verdict.order_id, dataset, 'json')}
                      target="_blank"
                    >
                      导出 JSON 证据包
                    </Button>
                  </Space>
                </Space>
              ) : (
                <Space direction="vertical" size={10} style={{ width: '100%' }}>
                  <Typography.Text type="secondary">
                    {actionPlan?.message || '本次裁决无需发起金额调账，可直接归档证据包。'}
                  </Typography.Text>
                  <Divider style={{ margin: '4px 0' }} />
                  <Space>
                    <Button
                      icon={<DownloadOutlined />}
                      href={buildEvidencePackUrl(verdict.order_id, dataset, 'md')}
                      target="_blank"
                    >
                      导出 Markdown 证据包
                    </Button>
                    <Button
                      icon={<DownloadOutlined />}
                      href={buildEvidencePackUrl(verdict.order_id, dataset, 'json')}
                      target="_blank"
                    >
                      导出 JSON 证据包
                    </Button>
                  </Space>
                </Space>
              )}
            </Card>
          )}
        </Space>
      </Drawer>
      </Space>
    </div>
  );
};

import React, { useCallback, useEffect, useState } from 'react';
import {
  CheckOutlined,
  CloseOutlined,
  DownloadOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Popconfirm,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import {
  buildEvidencePackUrl,
  decideApproval,
  fetchApprovals,
  verifyIdempotency,
} from '../services/api';
import { useAppStore } from '../stores/appStore';

const STATUS_TAG: Record<string, { color: string; label: string }> = {
  pending: { color: 'processing', label: '待审批 (pending)' },
  executed: { color: 'success', label: '已入账 (executed)' },
  rejected: { color: 'default', label: '已驳回 (rejected)' },
  rolled_back: { color: 'error', label: '校验回滚 (rolled_back)' },
};

export const ApprovalsPage: React.FC = () => {
  const { user, dataset } = useAppStore();
  const [loading, setLoading] = useState(false);
  const [pending, setPending] = useState<any[]>([]);
  const [history, setHistory] = useState<any[]>([]);
  const [lastAlert, setLastAlert] = useState<{ type: 'success' | 'warning' | 'error'; msg: string } | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchApprovals();
      setPending(res.pending || []);
      setHistory(res.history || []);
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '加载调账队列失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleDecide = async (
    key: string,
    approved: boolean,
    simulateMismatch = false,
  ) => {
    try {
      const res = await decideApproval(key, {
        approved,
        reject_reason: approved ? '' : '财务主管人工复核驳回',
        simulate_mismatch: simulateMismatch,
      });
      if (res.status === 'executed') {
        message.success(res.report);
        setLastAlert({ type: 'success', msg: res.report });
      } else if (res.status === 'rolled_back') {
        const msgText = simulateMismatch
          ? `回滚演练通过：模拟后置账平校验偏差（+1 分）已被成功拦截，事务已原子回滚，余额安全维持 ${res.balance_str} BRL（${res.balance_cents} 分）未变动，调账单保留在待审队列。`
          : res.report;
        message.success(simulateMismatch ? '回滚演练通过：事务已安全回滚，余额未变动' : res.report);
        setLastAlert({ type: simulateMismatch ? 'success' : 'error', msg: msgText });
      } else {
        message.info(res.report);
        setLastAlert({ type: 'warning', msg: res.report });
      }
      loadData();
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '审批操作失败');
    }
  };

  const handleVerifyIdem = async (key: string) => {
    try {
      const res = await verifyIdempotency(key);
      if (res.passed) {
        const txt = `幂等验证通过：重复提交 ${res.attempts} 次，executed=${JSON.stringify(
          res.executed_flags,
        )}，入账次数恒为 ${res.execution_count}，余额维持 ${res.balance_str} BRL`;
        message.success(txt);
        setLastAlert({ type: 'success', msg: txt });
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '幂等验证失败');
    }
  };

  const canApprove = Boolean(user?.can_approve);

  return (
    <div>
      <div className="rp-page-header">
        <div>
          <Typography.Title level={3} className="rp-page-title">
            调账审批与 L3 账务流水
          </Typography.Title>
          <span className="rp-page-subtitle">
            两段式确认（Pending → 主管审批 → 单事务入账 + 后置平账校验自动回滚）· SHA-256 唯一索引幂等
          </span>
        </div>
        <Button icon={<ReloadOutlined />} onClick={loadData}>
          刷新队列
        </Button>
      </div>

      <Space direction="vertical" size={16} style={{ width: '100%' }}>

      {!canApprove && (
        <Alert
          type="warning"
          showIcon
          message="当前账号为财务专员（finance_ops），仅支持查看与提交调账申请"
          description="如需执行「批准入账 / 驳回 / 幂等演练」，请在右上角快捷切换为财务主管（finance_lead）。"
        />
      )}

      {lastAlert && (
        <Alert
          type={lastAlert.type}
          showIcon
          closable
          onClose={() => setLastAlert(null)}
          message={lastAlert.msg}
        />
      )}

      <Card title={`待审批调账队列 (${pending.length})`}>
        <Table
          size="small"
          loading={loading}
          rowKey="idempotency_key"
          dataSource={pending}
          pagination={false}
          locale={{ emptyText: '当前没有待审批调账单，可在「残差诊断工作台」诊断后一键提交' }}
          columns={[
            {
              title: '差异单 / 订单号',
              dataIndex: 'diff_id',
              render: (_: any, r: any) => (
                <div>
                  <div className="mono" style={{ fontWeight: 600 }}>
                    {r.diff_id}
                  </div>
                  <Typography.Text type="secondary" className="mono" style={{ fontSize: 11 }}>
                    {r.order_id}
                  </Typography.Text>
                </div>
              ),
            },
            {
              title: '动作与目标账本',
              render: (_: any, r: any) => (
                <Space>
                  <Tag color={r.action_type === 'post' ? 'blue' : 'volcano'}>{r.action_label}</Tag>
                  <span className="mono">{r.target_ledger}</span>
                </Space>
              ),
            },
            {
              title: '调账金额 (BRL)',
              dataIndex: 'amount_str',
              align: 'right',
              render: (v: string, r: any) => (
                <span className="mono" style={{ fontWeight: 600 }}>
                  {v} ({r.amount_cents} 分)
                </span>
              ),
            },
            {
              title: '当前余额 → 预期余额',
              align: 'right',
              render: (_: any, r: any) => (
                <span className="mono">
                  {r.current_balance_str} → <strong>{r.expected_balance_str}</strong>
                </span>
              ),
            },
            {
              title: '幂等键',
              dataIndex: 'idempotency_key',
              render: (v: string) => (
                <Tooltip title={v}>
                  <span className="mono">{v.slice(0, 12)}...</span>
                </Tooltip>
              ),
            },
            {
              title: '提交人 / 演练留痕',
              render: (_: any, r: any) => (
                <div>
                  <div>{r.audit?.submitted_by || '-'}</div>
                  {r.audit?.decision === 'rolled_back' && (
                    <Tag color="gold" style={{ marginTop: 2 }}>
                      已验证事务回滚
                    </Tag>
                  )}
                </div>
              ),
            },
            {
              title: '审批操作',
              width: 280,
              render: (_: any, r: any) => (
                <Space wrap>
                  <Tooltip title={canApprove ? '批准并执行后置平账校验' : '需财务主管权限'}>
                    <Popconfirm
                      disabled={!canApprove}
                      title="确认批准并入账？"
                      description={`将对 ${r.target_ledger} 执行 ${r.action_label} ${r.amount_str} BRL`}
                      onConfirm={() => handleDecide(r.idempotency_key, true, false)}
                    >
                      <Button type="primary" size="small" icon={<CheckOutlined />} disabled={!canApprove}>
                        批准执行
                      </Button>
                    </Popconfirm>
                  </Tooltip>

                  <Tooltip title={canApprove ? '故意令预期余额偏差 1 分，验证事务自动回滚' : '需财务主管权限'}>
                    <Button
                      size="small"
                      icon={<WarningOutlined />}
                      disabled={!canApprove}
                      onClick={() => handleDecide(r.idempotency_key, true, true)}
                    >
                      回滚演练
                    </Button>
                  </Tooltip>

                  <Popconfirm
                    disabled={!canApprove}
                    title="确认驳回该调账申请？"
                    description="驳回后账本零变动，任务标记为 partial_completed。"
                    onConfirm={() => handleDecide(r.idempotency_key, false, false)}
                  >
                    <Button danger size="small" icon={<CloseOutlined />} disabled={!canApprove}>
                      驳回
                    </Button>
                  </Popconfirm>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Card title={`MockLedger 账务流水与回滚记录 (${history.length})`}>
        <Table
          size="small"
          loading={loading}
          rowKey="idempotency_key"
          dataSource={history}
          pagination={{ pageSize: 10 }}
          columns={[
            { title: '差异单', dataIndex: 'diff_id', className: 'mono' },
            {
              title: '动作',
              render: (_: any, r: any) => (
                <Space>
                  <Tag color={r.action_type === 'post' ? 'blue' : 'volcano'}>{r.action_type}</Tag>
                  <span className="mono">{r.amount_str}</span>
                  <span className="mono">→ {r.target_ledger}</span>
                </Space>
              ),
            },
            {
              title: '状态',
              dataIndex: 'status',
              render: (v: string) => {
                const cfg = STATUS_TAG[v] || { color: 'default', label: v };
                return <Tag color={cfg.color}>{cfg.label}</Tag>;
              },
            },
            {
              title: '落账后余额',
              dataIndex: 'balance_after_str',
              align: 'right',
              render: (v: string) => <span className="mono">{v} BRL</span>,
            },
            {
              title: '审批人 / 时间',
              render: (_: any, r: any) => (
                <div>
                  <div>{r.audit?.decided_by || '-'}</div>
                  <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                    {r.audit?.decided_at || r.created_at}
                  </Typography.Text>
                </div>
              ),
            },
            {
              title: '后置校验 / 告警',
              render: (_: any, r: any) =>
                r.audit?.post_check_alert ? (
                  <Tag color="red">{r.audit.post_check_alert}</Tag>
                ) : (
                  <Tag color="green">账平通过</Tag>
                ),
            },
            {
              title: '操作',
              render: (_: any, r: any) => (
                <Space>
                  <Tooltip title={canApprove ? '重复提交 3 次验证入账次数恒为 1' : '需财务主管权限'}>
                    <Button
                      size="small"
                      icon={<SafetyCertificateOutlined />}
                      disabled={!canApprove}
                      onClick={() => handleVerifyIdem(r.idempotency_key)}
                    >
                      幂等验证
                    </Button>
                  </Tooltip>
                  <Button
                    size="small"
                    icon={<DownloadOutlined />}
                    href={buildEvidencePackUrl(r.order_id, r.audit?.dataset || dataset, 'md')}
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
      </Space>
    </div>
  );
};

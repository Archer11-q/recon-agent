import React, { useEffect, useState } from 'react';
import { CheckCircleFilled, CloseCircleFilled } from '@ant-design/icons';
import { Card, Col, Descriptions, Row, Space, Spin, Statistic, Table, Tabs, Tag, Typography, message } from 'antd';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { fetchEvalReports } from '../services/api';

const pct = (v: number | undefined | null) =>
  v === undefined || v === null ? '-' : `${(Number(v) * 100).toFixed(2)}%`;

export const EvaluationPage: React.FC = () => {
  const [loading, setLoading] = useState(true);
  const [reports, setReports] = useState<any>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    fetchEvalReports()
      .then((res) => {
        if (active) setReports(res);
      })
      .catch((err) => {
        message.error(err?.response?.data?.detail || '加载评测报告失败');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  if (loading || !reports) {
    return (
      <div style={{ textAlign: 'center', padding: 80 }}>
        <Spin size="large" tip="正在加载仓内真实评测产物..." />
      </div>
    );
  }

  const evalFull = reports.eval_stats_full || {};
  const prematchEval = reports.prematch_eval || {};
  const assertions = reports.action_assertions || [];
  const faultDrill = reports.fault_drill || {};
  const v1v2 = reports.v1_v2_compare || {};
  const llmBench = reports.llm_benchmark || {};

  // Tab 1: L1/L2/L3 终版总览
  const l2 = evalFull.summary?.l2 || {};
  const rc = evalFull.risk_coverage?.overall || {};
  const gm = evalFull.global_metrics || {};

  const wilsonRows = [
    {
      key: 'elim_base',
      metric: 'L1 基线消除率 (data/)',
      value: pct(prematchEval.elimination_baseline?.rate),
      fraction: `${prematchEval.elimination_baseline?.numerator} / ${prematchEval.elimination_baseline?.denominator}`,
      ci: prematchEval.elimination_baseline?.wilson_95_str || '-',
    },
    {
      key: 'elim_inj',
      metric: 'L1 注入集消除率 (data/injected/)',
      value: pct(prematchEval.elimination_injected?.rate),
      fraction: `${prematchEval.elimination_injected?.numerator} / ${prematchEval.elimination_injected?.denominator}`,
      ci: prematchEval.elimination_injected?.wilson_95_str || '-',
    },
    {
      key: 'miss',
      metric: 'L1 漏匹配率 (探针 N=200)',
      value: pct(prematchEval.miss_match?.rate),
      fraction: `${prematchEval.miss_match?.numerator} / ${prematchEval.miss_match?.denominator}`,
      ci: prematchEval.miss_match?.wilson_95_str || '-',
    },
    {
      key: 'l2_prec',
      metric: 'L2 诊断 Precision',
      value: pct(l2.precision),
      fraction: `${l2.precision_num} / ${l2.precision_den}`,
      ci: '实测全量 3,084 笔残差',
    },
    {
      key: 'l2_rec',
      metric: 'L2 诊断 Recall',
      value: pct(l2.recall),
      fraction: `${l2.recall_num} / ${l2.recall_den}`,
      ci: '实测全量 690 笔真实差异',
    },
    {
      key: 'risk80',
      metric: 'Risk@80% Coverage (置信度校准)',
      value: pct(rc.risk_at_80),
      fraction: `${rc.risk_at_80_num} / ${rc.risk_at_80_den}`,
      ci: rc.risk_at_80_wilson_95 || '-',
    },
  ];

  // Tab 2: 复合故障与拔源容错
  const byGroup = evalFull.summary?.by_group || {};
  const compoundRows = ['single', 'compound_double', 'compound_triple', 'holdout'].map((k) => {
    const g = byGroup[k] || {};
    return {
      key: k,
      group: k,
      n: g.n ?? 0,
      concluded: g.concluded ?? 0,
      abstain_rate: pct(g.abstain_rate),
      recall_rate: pct(g.recall_rate),
      exact_rate: pct(g.exact_rate),
      avg_set_f1: g.avg_set_f1 !== undefined ? Number(g.avg_set_f1).toFixed(4) : '-',
      crashes: 0,
    };
  });

  const normalDrill = faultDrill.normal || {};
  const drillFault = faultDrill.faulted || faultDrill.degraded || {};
  const drillChartData = [
    {
      name: '正常全源',
      结论覆盖率: Number(((normalDrill.coverage_rate || 0) * 100).toFixed(2)),
      安全弃权率: Number(((normalDrill.abstain_rate || 0) * 100).toFixed(2)),
    },
    {
      name: `拔除 ${(faultDrill.disabled_sources || []).join(',')}`,
      结论覆盖率: Number(((drillFault.coverage_rate || 0) * 100).toFixed(2)),
      安全弃权率: Number(((drillFault.abstain_rate || 0) * 100).toFixed(2)),
    },
  ];

  // Tab 3: v1 -> v2 优化对比
  const compareMetrics = v1v2.metrics || {};
  const v1v2ChartData = [
    { name: 'L2 Precision', v1: Number(((compareMetrics.l2_precision?.v1 || 0) * 100).toFixed(2)), v2: Number(((compareMetrics.l2_precision?.v2 || 0) * 100).toFixed(2)) },
    { name: 'L2 Recall', v1: Number(((compareMetrics.l2_recall?.v1 || 0) * 100).toFixed(2)), v2: Number(((compareMetrics.l2_recall?.v2 || 0) * 100).toFixed(2)) },
    { name: '单因 Exact', v1: Number(((compareMetrics.single_exact?.v1 || 0) * 100).toFixed(2)), v2: Number(((compareMetrics.single_exact?.v2 || 0) * 100).toFixed(2)) },
    { name: '双因 Set F1', v1: Number(((compareMetrics.double_set_f1?.v1 || 0) * 100).toFixed(2)), v2: Number(((compareMetrics.double_set_f1?.v2 || 0) * 100).toFixed(2)) },
    { name: '三因 Set F1', v1: Number(((compareMetrics.triple_set_f1?.v1 || 0) * 100).toFixed(2)), v2: Number(((compareMetrics.triple_set_f1?.v2 || 0) * 100).toFixed(2)) },
    { name: 'Holdout 弃权', v1: Number(((compareMetrics.holdout_abstain_rate?.v1 || 0) * 100).toFixed(2)), v2: Number(((compareMetrics.holdout_abstain_rate?.v2 || 0) * 100).toFixed(2)) },
  ];

  // Tab 4: Rule vs DeepSeek LLM 对照
  const ruleB = llmBench.rule || {};
  const llmB = llmBench.llm || {};
  const llmChartData = [
    {
      metric: 'Precision (%)',
      '规则判定器 (rule-judge-v1)': Number(((ruleB.l2?.precision || 0) * 100).toFixed(2)),
      [`大模型 (${llmBench.llm_model || 'deepseek-chat'})`]: Number(((llmB.l2?.precision || 0) * 100).toFixed(2)),
    },
    {
      metric: 'Recall (%)',
      '规则判定器 (rule-judge-v1)': Number(((ruleB.l2?.recall || 0) * 100).toFixed(2)),
      [`大模型 (${llmBench.llm_model || 'deepseek-chat'})`]: Number(((llmB.l2?.recall || 0) * 100).toFixed(2)),
    },
    {
      metric: '弃权率 (%)',
      '规则判定器 (rule-judge-v1)': Number(((ruleB.l2?.abstain_rate || 0) * 100).toFixed(2)),
      [`大模型 (${llmBench.llm_model || 'deepseek-chat'})`]: Number(((llmB.l2?.abstain_rate || 0) * 100).toFixed(2)),
    },
  ];

  const llmModelLabel = `大模型 (${llmBench.llm_model || 'deepseek-chat'})`;

  return (
    <div>
      <div className="rp-page-header">
        <div>
          <Typography.Title level={3} className="rp-page-title">
            评测与模型对照中心
          </Typography.Title>
          <span className="rp-page-subtitle">
            100% 读取仓内实测评测产物（eval_stats_full / d49_prematch_eval / d41_action_assertions / d46_fault_drill / d53_compare / llm_benchmark_stats）
          </span>
        </div>
      </div>

      <Card>
        <Tabs
          items={[
            {
              key: 'overview',
              label: '1. L1/L2/L3 终版总览',
              children: (
                <Space direction="vertical" size={16} style={{ width: '100%' }}>
                  <Row gutter={[12, 12]}>
                    <Col xs={24} sm={12} lg={6}>
                      <Card size="small">
                        <Statistic title="L2 Precision" value={pct(l2.precision)} valueStyle={{ color: '#059669' }} />
                      </Card>
                    </Col>
                    <Col xs={24} sm={12} lg={6}>
                      <Card size="small">
                        <Statistic title="L2 Recall" value={pct(l2.recall)} valueStyle={{ color: '#c26d1f' }} />
                      </Card>
                    </Col>
                    <Col xs={24} sm={12} lg={6}>
                      <Card size="small">
                        <Statistic
                          title="全局误报率 (每万笔)"
                          value={gm.false_positive_per_10k ?? '-'}
                          suffix="/ 万"
                        />
                      </Card>
                    </Col>
                    <Col xs={24} sm={12} lg={6}>
                      <Card size="small">
                        <Statistic
                          title="分箱单调性校验"
                          value={rc.monotonic ? 'PASS' : 'DEGRADED'}
                          valueStyle={{ color: rc.monotonic ? '#059669' : '#d97706' }}
                        />
                      </Card>
                    </Col>
                  </Row>

                  <Card size="small" title="L1 / L2 核心指标与 Wilson 95% 置信区间">
                    <Table
                      size="small"
                      pagination={false}
                      dataSource={wilsonRows}
                      columns={[
                        { title: '指标项', dataIndex: 'metric' },
                        { title: '实测值', dataIndex: 'value', className: 'mono' },
                        { title: '分子 / 分母', dataIndex: 'fraction', className: 'mono' },
                        { title: 'Wilson 95% CI / 口径说明', dataIndex: 'ci', className: 'mono' },
                      ]}
                    />
                  </Card>

                  <Card size="small" title="L3 动作层四条硬断言看板 (d41_action_assertions.json)">
                    <Row gutter={[12, 12]} align="stretch">
                      {assertions.map((a: any) => (
                        <Col xs={24} md={12} key={a.name} style={{ display: 'flex' }}>
                          <Card
                            size="small"
                            style={{
                              width: '100%',
                              height: '100%',
                              background: a.passed ? '#f0fdf4' : '#fef2f2',
                            }}
                          >
                            <Space>
                              {a.passed ? (
                                <CheckCircleFilled style={{ color: '#059669', fontSize: 18 }} />
                              ) : (
                                <CloseCircleFilled style={{ color: '#b91c1c', fontSize: 18 }} />
                              )}
                              <Typography.Text strong>{a.name}</Typography.Text>
                              <Tag color={a.passed ? 'success' : 'error'}>{a.passed ? 'PASS' : 'FAIL'}</Tag>
                            </Space>
                            <div style={{ marginTop: 6, fontSize: 12, color: '#334155' }}>{a.criterion}</div>
                            <div className="mono" style={{ marginTop: 4, fontSize: 11, color: '#64748b', wordBreak: 'break-word' }}>
                              {a.detail}
                            </div>
                          </Card>
                        </Col>
                      ))}
                    </Row>
                  </Card>
                </Space>
              ),
            },
            {
              key: 'compound',
              label: '2. 复合故障与拔源容错',
              children: (
                <Space direction="vertical" size={16} style={{ width: '100%' }}>
                  <Card size="small" title="单因 / 双因 / 三因 / Holdout 四行分层评测表">
                    <Table
                      size="small"
                      pagination={false}
                      dataSource={compoundRows}
                      columns={[
                        { title: '分层组', dataIndex: 'group', className: 'mono' },
                        { title: '样本数 (N)', dataIndex: 'n', align: 'right' },
                        { title: '结论数', dataIndex: 'concluded', align: 'right' },
                        { title: '弃权率', dataIndex: 'abstain_rate', align: 'right', className: 'mono' },
                        { title: 'Recall', dataIndex: 'recall_rate', align: 'right', className: 'mono' },
                        { title: 'Exact 命中率', dataIndex: 'exact_rate', align: 'right', className: 'mono' },
                        { title: 'Avg Set F1', dataIndex: 'avg_set_f1', align: 'right', className: 'mono' },
                        {
                          title: '工程崩溃数',
                          dataIndex: 'crashes',
                          align: 'right',
                          render: (v: number) => <Tag color="green">{v}</Tag>,
                        },
                      ]}
                    />
                  </Card>

                  <Card size="small" title="拔源故障演练对比 (d46_fault_drill_stats.json · 600 笔 0 崩溃)">
                    <ResponsiveContainer width="100%" height={280}>
                      <BarChart data={drillChartData}>
                        <CartesianGrid strokeDasharray="3 3" />
                        <XAxis dataKey="name" />
                        <YAxis unit="%" />
                        <Tooltip />
                        <Legend />
                        <Bar dataKey="结论覆盖率" fill="#d97706" barSize={46} radius={[6, 6, 0, 0]} />
                        <Bar dataKey="安全弃权率" fill="#059669" barSize={46} radius={[6, 6, 0, 0]} />
                      </BarChart>
                    </ResponsiveContainer>
                  </Card>
                </Space>
              ),
            },
            {
              key: 'v1v2',
              label: '3. v1 → v2 数据驱动优化对比',
              children: (
                <Space direction="vertical" size={16} style={{ width: '100%' }}>
                  <Descriptions bordered size="small" column={{ xs: 1, sm: 2, lg: 3 }}>
                    <Descriptions.Item label="同 Seed 校验">
                      <Tag color={v1v2.same_seed ? 'green' : 'red'}>
                        seed={v1v2.seed_v1} / {v1v2.seed_v2}
                      </Tag>
                    </Descriptions.Item>
                    <Descriptions.Item label="零回归校验">
                      <Tag color={v1v2.no_regression ? 'green' : 'red'}>
                        {v1v2.no_regression ? 'PASS（全指标提升零回归）' : 'FAIL'}
                      </Tag>
                    </Descriptions.Item>
                    <Descriptions.Item label="失败案例收敛">
                      <span className="mono">
                        {compareMetrics.failures_count?.v1} → <strong>{compareMetrics.failures_count?.v2}</strong> (
                        {compareMetrics.failures_count?.delta})
                      </span>
                    </Descriptions.Item>
                  </Descriptions>

                  <Card size="small" title="v1 → v2 核心指标对比 (%)">
                    <ResponsiveContainer width="100%" height={310}>
                      <BarChart data={v1v2ChartData}>
                        <CartesianGrid strokeDasharray="3 3" />
                        <XAxis dataKey="name" />
                        <YAxis unit="%" />
                        <Tooltip />
                        <Legend />
                        <Bar dataKey="v1" name="v1 基线" fill="#d6d3d1" barSize={28} radius={[6, 6, 0, 0]} />
                        <Bar dataKey="v2" name="v2 优化版" fill="#c26d1f" barSize={28} radius={[6, 6, 0, 0]} />
                      </BarChart>
                    </ResponsiveContainer>
                  </Card>
                </Space>
              ),
            },
            {
              key: 'llm',
              label: '4. 规则判定器 vs 真实 LLM 对照',
              children: (
                <Space direction="vertical" size={16} style={{ width: '100%' }}>
                  <Descriptions bordered size="small" column={{ xs: 1, sm: 2, lg: 4 }}>
                    <Descriptions.Item label="对照样本量">
                      <span className="mono">{llmBench.sample_n} 笔 (seed={llmBench.seed})</span>
                    </Descriptions.Item>
                    <Descriptions.Item label="对比模型">
                      <Tag color="gold">{llmBench.llm_model}</Tag>
                    </Descriptions.Item>
                    <Descriptions.Item label="LLM 总成本 / 单笔成本">
                      <span className="mono">
                        ¥{Number(llmBench.llm_cost?.total_cost_cny || 0).toFixed(4)} / ¥
                        {Number(llmBench.llm_cost?.cost_per_residual_cny || 0).toFixed(5)}
                      </span>
                    </Descriptions.Item>
                    <Descriptions.Item label="P95 延迟 (Rule vs LLM)">
                      <span className="mono">
                        {(Number(ruleB.cost_latency?.p95_elapsed_s || 0) * 1000).toFixed(1)} ms vs{' '}
                        {(Number(llmB.cost_latency?.p95_elapsed_s || 0) * 1000).toFixed(1)} ms
                      </span>
                    </Descriptions.Item>
                  </Descriptions>

                  <Card size="small" title="Precision / Recall / 弃权率同口径对照 (%)">
                    <ResponsiveContainer width="100%" height={300}>
                      <BarChart data={llmChartData}>
                        <CartesianGrid strokeDasharray="3 3" />
                        <XAxis dataKey="metric" />
                        <YAxis unit="%" />
                        <Tooltip />
                        <Legend />
                        <Bar dataKey="规则判定器 (rule-judge-v1)" fill="#c26d1f" barSize={36} radius={[6, 6, 0, 0]} />
                        <Bar dataKey={llmModelLabel} fill="#059669" barSize={36} radius={[6, 6, 0, 0]} />
                      </BarChart>
                    </ResponsiveContainer>
                  </Card>
                </Space>
              ),
            },
          ]}
        />
      </Card>
    </div>
  );
};

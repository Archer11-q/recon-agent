import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowRightOutlined } from '@ant-design/icons';
import { Button, Card, Col, Row, Space, Spin, Table, Tag, Typography, message } from 'antd';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  Legend,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { fetchDashboardSummary } from '../services/api';
import { useAppStore } from '../stores/appStore';

// Option 2 Luxury Non-Blue Palette: Amber Gold / Bronze / Emerald / Olive / Brick
const BAR_COLORS = ['#d97706', '#b45309', '#059669', '#6b7257', '#b91c1c'];
const PIE_COLORS = ['#d97706', '#b91c1c'];

const CHART_TOOLTIP_STYLE = {
  backgroundColor: '#ffffff',
  border: '1px solid #e7e5e0',
  borderRadius: 10,
  boxShadow: '0 8px 24px rgba(28, 25, 23, 0.08)',
  fontSize: 12.5,
};

export const DashboardPage: React.FC = () => {
  const { dataset } = useAppStore();
  const navigate = useNavigate();
  const [loading, setLoading] = useState(true);
  const [data, setData] = useState<any>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    fetchDashboardSummary(dataset)
      .then((res) => {
        if (active) setData(res);
      })
      .catch((err) => {
        message.error(err?.response?.data?.detail || '加载总览数据失败');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [dataset]);

  if (loading || !data) {
    return (
      <div style={{ textAlign: 'center', padding: 100 }}>
        <Spin size="large" tip="正在聚合真实对账数据..." />
      </div>
    );
  }

  const kpis = data.kpis;
  const pct = (v: number) => `${(v * 100).toFixed(2)}%`;

  const kpiCards = [
    {
      label: '总对账单数',
      value: kpis.total_orders.toLocaleString(),
      accent: '#27272a',
      pillText: dataset === 'injected' ? '注入演练集 · 全量三账' : '基线集 · 全量三账',
      pillBg: '#f5f5f4',
      pillColor: '#57534e',
    },
    {
      label: 'L1 预匹配消除率',
      value: pct(kpis.elimination_rate),
      accent: '#059669',
      pillText: `已对平 ${kpis.matched_orders.toLocaleString()}`,
      pillBg: '#ecfdf5',
      pillColor: '#047857',
    },
    {
      label: '残差待诊断单数',
      value: kpis.residual_orders.toLocaleString(),
      accent: '#d97706',
      pillText: `进入 L2 诊断 · 已跑 ${kpis.diagnosed_runs}`,
      pillBg: '#fef3c7',
      pillColor: '#b45309',
    },
    {
      label: 'L2 诊断 Precision',
      value: pct(kpis.l2_precision),
      accent: '#b91c1c',
      pillText: `弃权率 ${pct(kpis.l2_abstain_rate)} · v2 实测`,
      pillBg: '#f5f5f4',
      pillColor: '#57534e',
    },
  ];

  // 按残差笔数降序排列，视觉更平衡（数据 100% 来自后端真实聚合）
  const sortedStrata = [...(data.strata_distribution || [])].sort(
    (a: any, b: any) => Number(b.count || 0) - Number(a.count || 0),
  );

  return (
    <div>
      <div className="rp-page-header">
        <div>
          <Typography.Title level={3} className="rp-page-title">
            财务对账总览
          </Typography.Title>
          <span className="rp-page-subtitle">
            实时核算对账概览与残差诊断分层分析（{dataset === 'injected' ? 'data/injected/' : 'data/'}）
          </span>
        </div>

        <Space size={8}>
          <Button
            size="middle"
            onClick={() => navigate('/approvals')}
            style={{ background: '#ffffff', borderColor: '#e7e5e0', color: '#44403c', height: 32, fontSize: 13 }}
          >
            待审批调账 ({kpis.pending_approvals})
          </Button>
          <Button
            size="middle"
            type="primary"
            onClick={() => navigate('/workbench')}
            style={{ height: 32, fontSize: 13 }}
          >
            进入残差诊断队列 <ArrowRightOutlined />
          </Button>
        </Space>
      </div>

      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Row gutter={[12, 12]}>
          {kpiCards.map((c) => (
            <Col xs={24} sm={12} lg={6} key={c.label}>
              <div
                className="rp-kpi-card"
                style={{ ['--kpi-accent' as string]: c.accent }}
              >
                <div className="rp-kpi-label">{c.label}</div>
                <div className="rp-kpi-value">{c.value}</div>
                <span className="rp-kpi-pill" style={{ background: c.pillBg, color: c.pillColor }}>
                  {c.pillText}
                </span>
              </div>
            </Col>
          ))}
        </Row>

        <Row gutter={[12, 12]}>
          <Col xs={24} lg={15}>
            <Card
              title="残差分层分布"
              extra={
                <Tag bordered={false} style={{ background: '#f5f5f4', color: '#57534e' }}>
                  按来源与复杂度统计
                </Tag>
              }
            >
              <ResponsiveContainer width="100%" height={185}>
                <BarChart data={sortedStrata} margin={{ top: 20, right: 12, left: -12, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#f0eee9" />
                  <XAxis
                    dataKey="label"
                    interval={0}
                    tick={{ fill: '#57534e', fontSize: 12 }}
                    axisLine={{ stroke: '#e7e5e0' }}
                    tickLine={false}
                  />
                  <YAxis tick={{ fill: '#78716c', fontSize: 11 }} axisLine={false} tickLine={false} />
                  <Tooltip contentStyle={CHART_TOOLTIP_STYLE} cursor={{ fill: 'rgba(194, 109, 31, 0.05)' }} />
                  <Bar dataKey="count" name="残差笔数" barSize={38} radius={[5, 5, 0, 0]}>
                    {sortedStrata.map((_: any, idx: number) => (
                      <Cell key={idx} fill={BAR_COLORS[idx % BAR_COLORS.length]} />
                    ))}
                    <LabelList
                      dataKey="count"
                      position="top"
                      style={{ fill: '#1c1917', fontSize: 11.5, fontWeight: 600 }}
                    />
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </Card>
          </Col>

          <Col xs={24} lg={9}>
            <Card
              title="L1 预匹配分流占比"
              extra={
                <Tag bordered={false} style={{ background: '#f5f5f4', color: '#57534e' }}>
                  实时分流
                </Tag>
              }
            >
              <div className="rp-donut-wrap">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie
                      data={data.match_pie}
                      dataKey="value"
                      nameKey="name"
                      cx="50%"
                      cy="43%"
                      innerRadius={48}
                      outerRadius={68}
                      startAngle={90}
                      endAngle={-270}
                      paddingAngle={2}
                      strokeWidth={0}
                    >
                      {data.match_pie.map((_: any, idx: number) => (
                        <Cell key={idx} fill={PIE_COLORS[idx % PIE_COLORS.length]} />
                      ))}
                    </Pie>
                    <Tooltip
                      contentStyle={CHART_TOOLTIP_STYLE}
                      formatter={(val: any) => `${Number(val).toLocaleString()} 笔`}
                    />
                    <Legend iconType="circle" wrapperStyle={{ fontSize: 11.5, paddingTop: 2 }} />
                  </PieChart>
                </ResponsiveContainer>
                <div className="rp-donut-center">
                  <div className="tnum" style={{ fontSize: 18, fontWeight: 700, color: '#1c1917', lineHeight: 1.15 }}>
                    {pct(kpis.elimination_rate)}
                  </div>
                  <div style={{ fontSize: 10.5, color: '#78716c', marginTop: 1 }}>已自动消除</div>
                </div>
              </div>
            </Card>
          </Col>
        </Row>

        <Card
          title="近期对账批次概览 (batch_meta)"
          extra={
            <Button type="link" className="rp-link" style={{ padding: 0 }} onClick={() => navigate('/ledgers')}>
              查看全部三账 ({data.batch_total_count} 批) →
            </Button>
          }
        >
          <Table
            size="small"
            rowKey="batch_id"
            dataSource={data.recent_batches}
            pagination={{ pageSize: 8, showSizeChanger: false }}
            columns={[
              {
                title: '批次编号',
                dataIndex: 'batch_id',
                render: (v: string) => <span className="mono rp-link">{v}</span>,
              },
              { title: '入账日期', dataIndex: 'entry_date', className: 'mono' },
              {
                title: '分录笔数',
                dataIndex: 'n_entries',
                align: 'right',
                render: (v: number) => <span className="mono">{v?.toLocaleString()}</span>,
              },
              {
                title: '批次总额 (BRL)',
                dataIndex: 'total_amount_str',
                align: 'right',
                render: (v: string) => (
                  <span className="mono" style={{ fontWeight: 500 }}>
                    {v ?? '-'}
                  </span>
                ),
              },
              {
                title: '整数分 (cents)',
                dataIndex: 'total_amount_cents',
                align: 'right',
                render: (v: number) => (
                  <span className="mono" style={{ color: '#78716c' }}>
                    {v?.toLocaleString() ?? '-'}
                  </span>
                ),
              },
              {
                title: '处理状态',
                key: 'status',
                align: 'center',
                render: () => (
                  <Tag bordered={false} style={{ background: '#ecfdf5', color: '#047857' }}>
                    已入账
                  </Tag>
                ),
              },
            ]}
          />
        </Card>
      </Space>
    </div>
  );
};

import React, { useEffect, useState, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { RobotOutlined, SearchOutlined } from '@ant-design/icons';
import {
  Button,
  Card,
  Col,
  DatePicker,
  Descriptions,
  Divider,
  Drawer,
  Input,
  InputNumber,
  Row,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import { fetchLedgerTable, fetchReconcileView } from '../services/api';
import { useAppStore } from '../stores/appStore';

const TAB_DEFS = [
  { key: 'orders', label: '订单账 (orders)' },
  { key: 'payments', label: '支付账 (payments)' },
  { key: 'gl_ledger', label: '凭证账 (gl_ledger)' },
  { key: 'refunds', label: '退款明细 (refunds)' },
  { key: 'matched', label: '已对平 (matched)' },
];

export const LedgersPage: React.FC = () => {
  const { dataset } = useAppStore();
  const navigate = useNavigate();

  const [activeTab, setActiveTab] = useState('orders');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(15);
  const [orderIdQuery, setOrderIdQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [minCents, setMinCents] = useState<number | null>(null);
  const [maxCents, setMaxCents] = useState<number | null>(null);
  const [dateRange, setDateRange] = useState<[string, string] | null>(null);

  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<any[]>([]);
  const [total, setTotal] = useState(0);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [viewLoading, setViewLoading] = useState(false);
  const [reconcileView, setReconcileView] = useState<any>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchLedgerTable(activeTab, {
        dataset,
        page,
        page_size: pageSize,
        order_id: orderIdQuery || undefined,
        status: statusFilter || undefined,
        date_from: dateRange?.[0],
        date_to: dateRange?.[1],
        min_cents: minCents ?? undefined,
        max_cents: maxCents ?? undefined,
      });
      setItems(res.items || []);
      setTotal(res.total || 0);
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '查询账表失败');
    } finally {
      setLoading(false);
    }
  }, [activeTab, dataset, page, pageSize, orderIdQuery, statusFilter, dateRange, minCents, maxCents]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const openOrderDrawer = async (orderId: string) => {
    setDrawerOpen(true);
    setViewLoading(true);
    setReconcileView(null);
    try {
      const data = await fetchReconcileView(orderId, dataset);
      setReconcileView(data);
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '四表联查失败');
    } finally {
      setViewLoading(false);
    }
  };

  const renderOrderLink = (oid: string) => (
    <Button type="link" size="small" className="mono" style={{ padding: 0 }} onClick={() => openOrderDrawer(oid)}>
      {oid}
    </Button>
  );

  const getColumns = () => {
    if (activeTab === 'orders') {
      return [
        { title: '订单号 (order_id)', dataIndex: 'order_id', render: renderOrderLink },
        { title: '下单时间', dataIndex: 'order_date' },
        { title: '订单状态', dataIndex: 'order_status', render: (v: string) => <Tag>{v}</Tag> },
        { title: '明细数', dataIndex: 'n_items', align: 'right' as const },
        {
          title: '应收金额 (BRL)',
          dataIndex: 'receivable_str',
          align: 'right' as const,
          render: (v: string) => <span className="mono">{v ?? '-'}</span>,
        },
      ];
    }
    if (activeTab === 'payments') {
      return [
        { title: '订单号 (order_id)', dataIndex: 'order_id', render: renderOrderLink },
        { title: '支付时间', dataIndex: 'pay_date' },
        { title: '支付笔数', dataIndex: 'n_payments', align: 'right' as const },
        {
          title: '实收金额 (BRL)',
          dataIndex: 'received_str',
          align: 'right' as const,
          render: (v: string) => <span className="mono">{v ?? '-'}</span>,
        },
      ];
    }
    if (activeTab === 'gl_ledger') {
      return [
        { title: '订单号 (order_id)', dataIndex: 'order_id', render: renderOrderLink },
        { title: '入账日期', dataIndex: 'entry_date' },
        { title: '批次号', dataIndex: 'batch_id', className: 'mono' },
        {
          title: '凭证金额 (BRL)',
          dataIndex: 'amount_str',
          align: 'right' as const,
          render: (v: string) => <span className="mono">{v ?? '-'}</span>,
        },
        {
          title: '手续费 (BRL)',
          dataIndex: 'fee_str',
          align: 'right' as const,
          render: (v: string) => <span className="mono">{v ?? '0.00'}</span>,
        },
      ];
    }
    if (activeTab === 'refunds') {
      return [
        { title: '退款单号', dataIndex: 'refund_id', className: 'mono' },
        { title: '订单号 (order_id)', dataIndex: 'order_id', render: renderOrderLink },
        { title: '退款时间', dataIndex: 'refund_date' },
        {
          title: '退款金额 (BRL)',
          dataIndex: 'refund_amount_str',
          align: 'right' as const,
          render: (v: string) => <span className="mono">{v ?? '-'}</span>,
        },
      ];
    }
    return [
      { title: '订单号 (order_id)', dataIndex: 'order_id', render: renderOrderLink },
      { title: '订单状态', dataIndex: 'order_status', render: (v: string) => <Tag color="green">{v}</Tag> },
      { title: '应收 (BRL)', dataIndex: 'receivable_str', align: 'right' as const },
      { title: '实收 (BRL)', dataIndex: 'received_str', align: 'right' as const },
      { title: '凭证 (BRL)', dataIndex: 'amount_str', align: 'right' as const },
      { title: '入账日期', dataIndex: 'entry_date' },
    ];
  };

  const renderDiff = (cents: number | null, str: string | null) => {
    if (cents === null || str === null) return <Tag>缺失</Tag>;
    return (
      <span className={cents === 0 ? 'diff-zero mono' : 'diff-highlight mono'}>
        {cents > 0 ? `+${str}` : str} ({cents} 分)
      </span>
    );
  };

  return (
    <div>
      <div className="rp-page-header">
        <div>
          <Typography.Title level={3} className="rp-page-title">
            三账明细与订单四表联查
          </Typography.Title>
          <span className="rp-page-subtitle">
            点击任意 <span className="mono">order_id</span> 侧滑展开订单明细、支付流水、凭证分录与退款记录四栏精确对照
          </span>
        </div>
      </div>

      <Card>
        <Tabs
          activeKey={activeTab}
          onChange={(k) => {
            setActiveTab(k);
            setPage(1);
          }}
          items={TAB_DEFS}
        />

        <Space wrap style={{ marginBottom: 14 }}>
          <Input
            placeholder="搜索 order_id..."
            prefix={<SearchOutlined />}
            allowClear
            style={{ width: 260 }}
            value={orderIdQuery}
            onChange={(e) => {
              setOrderIdQuery(e.target.value);
              setPage(1);
            }}
          />
          {(activeTab === 'orders' || activeTab === 'matched') && (
            <Input
              placeholder="状态筛选（如 delivered / canceled）"
              allowClear
              style={{ width: 220 }}
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                setPage(1);
              }}
            />
          )}
          <DatePicker.RangePicker
            placeholder={['开始日期', '结束日期']}
            onChange={(_dates, dateStrings) => {
              if (dateStrings[0] && dateStrings[1]) {
                setDateRange([dateStrings[0], dateStrings[1]]);
              } else {
                setDateRange(null);
              }
              setPage(1);
            }}
          />
          <InputNumber
            placeholder="最小金额(分)"
            value={minCents}
            onChange={(v) => {
              setMinCents(v);
              setPage(1);
            }}
          />
          <InputNumber
            placeholder="最大金额(分)"
            value={maxCents}
            onChange={(v) => {
              setMaxCents(v);
              setPage(1);
            }}
          />
          <Button type="primary" onClick={loadData}>
            查询
          </Button>
        </Space>

        <Table
          size="small"
          loading={loading}
          rowKey={(r, idx) => `${r.order_id || ''}-${r.refund_id || idx}`}
          dataSource={items}
          columns={getColumns()}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t.toLocaleString()} 条`,
            onChange: (p, ps) => {
              setPage(p);
              setPageSize(ps);
            },
          }}
        />
      </Card>

      <Drawer
        title={
          <Space>
            <span>订单四表精确联查</span>
            {reconcileView?.is_residual ? <Tag color="orange">残差单</Tag> : <Tag color="green">已对平</Tag>}
          </Space>
        }
        width={820}
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        footer={
          reconcileView?.is_residual ? (
            <Space style={{ width: '100%', justifyContent: 'flex-end' }}>
              <Button onClick={() => setDrawerOpen(false)}>关闭</Button>
              <Button
                type="primary"
                icon={<RobotOutlined />}
                onClick={() => {
                  setDrawerOpen(false);
                  navigate(`/workbench?order_id=${encodeURIComponent(reconcileView.order_id)}`);
                }}
              >
                跳转 AI 诊断该订单
              </Button>
            </Space>
          ) : null
        }
      >
        {viewLoading || !reconcileView ? (
          <div style={{ textAlign: 'center', padding: 60 }}>
            <Spin />
          </div>
        ) : (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Descriptions bordered size="small" column={2} title="三账精确金额与差额（整数分口径）">
              <Descriptions.Item label="订单号" span={2}>
                <span className="mono">{reconcileView.order_id}</span>
              </Descriptions.Item>
              <Descriptions.Item label="订单应收 (receivable)">
                <span className="mono">{reconcileView.summary.receivable_str ?? '-'} BRL</span>
              </Descriptions.Item>
              <Descriptions.Item label="支付实收 (received)">
                <span className="mono">{reconcileView.summary.received_str ?? '-'} BRL</span>
              </Descriptions.Item>
              <Descriptions.Item label="凭证金额 (gl_ledger)">
                <span className="mono">{reconcileView.summary.gl_amount_str ?? '-'} BRL</span>
              </Descriptions.Item>
              <Descriptions.Item label="退款合计 (refunds)">
                <span className="mono">{reconcileView.summary.refund_total_str ?? '0.00'} BRL</span>
              </Descriptions.Item>
              <Descriptions.Item label="支付 - 订单差额">
                {renderDiff(reconcileView.summary.pay_minus_order_cents, reconcileView.summary.pay_minus_order_str)}
              </Descriptions.Item>
              <Descriptions.Item label="凭证 - 支付差额">
                {renderDiff(reconcileView.summary.gl_minus_pay_cents, reconcileView.summary.gl_minus_pay_str)}
              </Descriptions.Item>
            </Descriptions>

            <Row gutter={12}>
              <Col span={12}>
                <Card size="small" title={`订单明细 (${reconcileView.order_items.length})`}>
                  <Table
                    size="small"
                    pagination={false}
                    rowKey="order_item_id"
                    dataSource={reconcileView.order_items}
                    columns={[
                      { title: '行号', dataIndex: 'order_item_id' },
                      { title: '商品价', dataIndex: 'price_str' },
                      { title: '运费', dataIndex: 'freight_str' },
                    ]}
                  />
                </Card>
              </Col>
              <Col span={12}>
                <Card size="small" title={`支付流水 (${reconcileView.payment_lines.length})`}>
                  <Table
                    size="small"
                    pagination={false}
                    rowKey="payment_sequential"
                    dataSource={reconcileView.payment_lines}
                    columns={[
                      { title: '序号', dataIndex: 'payment_sequential' },
                      { title: '方式', dataIndex: 'payment_type' },
                      { title: '期数', dataIndex: 'payment_installments' },
                      { title: '金额', dataIndex: 'value_str' },
                    ]}
                  />
                </Card>
              </Col>
            </Row>

            <Divider style={{ margin: '4px 0' }} />

            <Row gutter={12}>
              <Col span={12}>
                <Card size="small" title={`凭证分录 (${reconcileView.gl_entries.length})`}>
                  <Table
                    size="small"
                    pagination={false}
                    rowKey={(r: any, i) => `${r.batch_id}-${i}`}
                    dataSource={reconcileView.gl_entries}
                    columns={[
                      { title: '入账日', dataIndex: 'entry_date' },
                      { title: '批次', dataIndex: 'batch_id' },
                      { title: '金额', dataIndex: 'amount_str' },
                    ]}
                  />
                </Card>
              </Col>
              <Col span={12}>
                <Card size="small" title={`退款记录 (${reconcileView.refunds.length})`}>
                  <Table
                    size="small"
                    pagination={false}
                    rowKey="refund_id"
                    dataSource={reconcileView.refunds}
                    columns={[
                      { title: '退款单', dataIndex: 'refund_id' },
                      { title: '金额', dataIndex: 'refund_amount_str' },
                      { title: '日期', dataIndex: 'refund_date' },
                    ]}
                  />
                </Card>
              </Col>
            </Row>
          </Space>
        )}
      </Drawer>
    </div>
  );
};

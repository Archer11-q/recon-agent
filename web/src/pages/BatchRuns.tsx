import React, { useCallback, useEffect, useState } from 'react';
import {
  PlayCircleOutlined,
  RedoOutlined,
  ReloadOutlined,
  SelectOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Col,
  InputNumber,
  Modal,
  Progress,
  Row,
  Segmented,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import { fetchBatchList, fetchResiduals, resumeBatchJob, startBatchJob } from '../services/api';
import { useAppStore } from '../stores/appStore';

const RUN_STATUS_COLOR: Record<string, string> = {
  succeeded: 'green',
  abstained: 'orange',
  rejected: 'red',
  running: 'processing',
  pending: 'default',
  failed: 'volcano',
};

export const BatchRunsPage: React.FC = () => {
  const { dataset } = useAppStore();

  const [pickMode, setPickMode] = useState<'auto' | 'manual'>('auto');
  const [count, setCount] = useState(12);
  const [stratum, setStratum] = useState<string>('single');
  const [interruptAfter, setInterruptAfter] = useState<number>(4);

  // 手动勾选残差单状态
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerLoading, setPickerLoading] = useState(false);
  const [pickerItems, setPickerItems] = useState<any[]>([]);
  const [selectedOrderIds, setSelectedOrderIds] = useState<string[]>([]);

  const [loading, setLoading] = useState(false);
  const [starting, setStarting] = useState(false);
  const [resumingId, setResumingId] = useState<string | null>(null);
  const [batches, setBatches] = useState<any[]>([]);
  const [selectedBatch, setSelectedBatch] = useState<any>(null);
  const [resumeBanner, setResumeBanner] = useState<string | null>(null);

  const loadBatches = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchBatchList();
      const list = res.items || [];
      setBatches(list);
      if (list.length > 0 && !selectedBatch) {
        setSelectedBatch(list[0]);
      } else if (selectedBatch) {
        const updated = list.find((b: any) => b.batch_id === selectedBatch.batch_id);
        if (updated) setSelectedBatch(updated);
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '加载批量任务失败');
    } finally {
      setLoading(false);
    }
  }, [selectedBatch]);

  useEffect(() => {
    loadBatches();
  }, []);

  const openOrderPicker = async () => {
    setPickerOpen(true);
    setPickerLoading(true);
    try {
      const res = await fetchResiduals({
        dataset,
        page: 1,
        page_size: 40,
        stratum: stratum || undefined,
      });
      setPickerItems(res.items || []);
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '加载候选残差单失败');
    } finally {
      setPickerLoading(false);
    }
  };

  const handleStart = async (withInterrupt: boolean) => {
    if (pickMode === 'manual' && selectedOrderIds.length === 0) {
      message.warning('请先勾选至少 1 笔残差单');
      return;
    }
    const totalN = pickMode === 'manual' ? selectedOrderIds.length : count;
    setStarting(true);
    setResumeBanner(null);
    try {
      const created = await startBatchJob({
        dataset,
        count: totalN,
        stratum: pickMode === 'auto' ? stratum || undefined : undefined,
        order_ids: pickMode === 'manual' ? selectedOrderIds : undefined,
        interrupt_after: withInterrupt ? Math.min(interruptAfter, Math.max(1, totalN - 1)) : 0,
      });
      setSelectedBatch(created);
      if (created.status === 'interrupted') {
        message.warning(
          `批量任务已在第 ${created.counts.completed + 1} 笔模拟进程强杀中断，已保存 SQLite Checkpoint，可点击「从 Checkpoint 恢复续跑」验证零重复执行`,
        );
      } else {
        message.success(`批量任务完成：共 ${created.counts.total} 笔`);
      }
      await loadBatches();
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '启动批量诊断失败');
    } finally {
      setStarting(false);
    }
  };

  const handleResume = async (batchId: string) => {
    setResumingId(batchId);
    try {
      const resumed = await resumeBatchJob(batchId);
      setSelectedBatch(resumed);
      const r = resumed.resume_report;
      const banner = `Checkpoint 续跑完成：跳过已完成单据 ${r.skipped_terminal} 笔（零重复执行），从断点续跑 ${r.resumed_from_checkpoint} 笔，继续执行剩余待跑 ${r.executed_from_pending} 笔。`;
      setResumeBanner(banner);
      message.success(banner);
      await loadBatches();
    } catch (err: any) {
      message.error(err?.response?.data?.detail || 'Checkpoint 恢复失败');
    } finally {
      setResumingId(null);
    }
  };

  return (
    <div>
      <div className="rp-page-header">
        <div>
          <Typography.Title level={3} className="rp-page-title">
            批量诊断与 Checkpoint 断点续跑
          </Typography.Title>
          <span className="rp-page-subtitle">
            直接封装 <span className="mono">agent/checkpoint.py</span>（SQLite RunStore + step 级快照），验证进程强杀后已完成单据零重复执行
          </span>
        </div>
        <Button icon={<ReloadOutlined />} onClick={loadBatches}>
          刷新列表
        </Button>
      </div>

      <Space direction="vertical" size={14} style={{ width: '100%' }}>
        <Card size="small" title="发起新批量诊断任务">
          <Space wrap size={14}>
            <Segmented
              size="small"
              value={pickMode}
              onChange={(v) => setPickMode(v as 'auto' | 'manual')}
              options={[
                { label: '按分层抽取', value: 'auto' },
                { label: '手动勾选残差单', value: 'manual' },
              ]}
            />

            {pickMode === 'auto' ? (
              <>
                <Space size={6}>
                  <span>抽取笔数：</span>
                  <InputNumber min={2} max={50} value={count} onChange={(v) => setCount(v || 10)} />
                </Space>
                <Space size={6}>
                  <span>残差分层：</span>
                  <Select
                    style={{ width: 185 }}
                    value={stratum}
                    onChange={setStratum}
                    options={[
                      { label: '单因注入 (single)', value: 'single' },
                      { label: '双因复合 (compound_double)', value: 'compound_double' },
                      { label: '三因复合 (compound_triple)', value: 'compound_triple' },
                      { label: 'Holdout 未知', value: 'holdout' },
                      { label: '自然残差', value: 'baseline_natural' },
                      { label: '不限分层', value: '' },
                    ]}
                  />
                </Space>
              </>
            ) : (
              <Space size={8}>
                <Button icon={<SelectOutlined />} onClick={openOrderPicker}>
                  勾选残差单（已选 {selectedOrderIds.length} 笔）
                </Button>
                {selectedOrderIds.length > 0 && (
                  <Button type="link" size="small" onClick={() => setSelectedOrderIds([])}>
                    清空
                  </Button>
                )}
              </Space>
            )}

            <Space size={6}>
              <span>模拟中断点（完成 N 笔后中断）：</span>
              <InputNumber min={1} max={49} value={interruptAfter} onChange={(v) => setInterruptAfter(v || 4)} />
            </Space>
            <Button
              type="primary"
              icon={<ThunderboltOutlined />}
              loading={starting}
              onClick={() => handleStart(true)}
            >
              发起并模拟中断（演练断点续跑）
            </Button>
            <Button icon={<PlayCircleOutlined />} loading={starting} onClick={() => handleStart(false)}>
              发起并直接跑完
            </Button>
          </Space>
        </Card>

        {resumeBanner && (
          <Alert type="success" showIcon closable onClose={() => setResumeBanner(null)} message={resumeBanner} />
        )}

        <Row gutter={14}>
          <Col xs={24} lg={10}>
            <Card title={`历史批量任务 (${batches.length})`} size="small">
              <Table
                size="small"
                loading={loading}
                rowKey="batch_id"
                dataSource={batches}
                pagination={{ pageSize: 6 }}
                onRow={(record) => ({
                  onClick: () => setSelectedBatch(record),
                  style: {
                    cursor: 'pointer',
                    background: selectedBatch?.batch_id === record.batch_id ? '#fef9ee' : undefined,
                  },
                })}
                columns={[
                  {
                    title: '任务 ID',
                    dataIndex: 'batch_id',
                    className: 'mono',
                    render: (v: string) => <span style={{ fontSize: 12 }}>{v}</span>,
                  },
                  {
                    title: '进度',
                    render: (_: any, r: any) => {
                      const pct = Math.round((r.counts.completed / Math.max(1, r.counts.total)) * 100);
                      return (
                        <Progress
                          percent={pct}
                          size="small"
                          status={r.status === 'interrupted' ? 'exception' : undefined}
                        />
                      );
                    },
                  },
                  {
                    title: '状态',
                    dataIndex: 'status',
                    render: (v: string) => (
                      <Tag color={v === 'completed' ? 'green' : v === 'interrupted' ? 'volcano' : 'processing'}>
                        {v}
                      </Tag>
                    ),
                  },
                ]}
              />
            </Card>
          </Col>

          <Col xs={24} lg={14}>
            <Card
              size="small"
              title={selectedBatch ? `任务明细 · ${selectedBatch.batch_id}` : '任务明细'}
              extra={
                selectedBatch && selectedBatch.recoverable_count > 0 ? (
                  <Button
                    type="primary"
                    size="small"
                    icon={<RedoOutlined />}
                    loading={resumingId === selectedBatch.batch_id}
                    onClick={() => handleResume(selectedBatch.batch_id)}
                  >
                    从 Checkpoint 恢复续跑 ({selectedBatch.recoverable_count} 笔待恢复)
                  </Button>
                ) : null
              }
            >
              {selectedBatch ? (
                <Space direction="vertical" size={12} style={{ width: '100%' }}>
                  <Row gutter={12}>
                    <Col span={6}>
                      <Statistic
                        title="已完成"
                        value={selectedBatch.counts.completed}
                        suffix={`/ ${selectedBatch.counts.total}`}
                      />
                    </Col>
                    <Col span={6}>
                      <Statistic
                        title="结论 (succeeded)"
                        value={selectedBatch.counts.succeeded}
                        valueStyle={{ color: '#059669' }}
                      />
                    </Col>
                    <Col span={6}>
                      <Statistic
                        title="弃权 (abstained)"
                        value={selectedBatch.counts.abstained}
                        valueStyle={{ color: '#d97706' }}
                      />
                    </Col>
                    <Col span={6}>
                      <Statistic
                        title="待恢复 (running+pending)"
                        value={selectedBatch.recoverable_count}
                        valueStyle={{ color: selectedBatch.recoverable_count > 0 ? '#b91c1c' : '#78716c' }}
                      />
                    </Col>
                  </Row>

                  <Table
                    size="small"
                    rowKey="run_id"
                    dataSource={selectedBatch.items}
                    pagination={{ pageSize: 8 }}
                    columns={[
                      { title: 'Run ID', dataIndex: 'run_id', className: 'mono', width: 175 },
                      { title: '订单号', dataIndex: 'order_id', className: 'mono', ellipsis: true },
                      {
                        title: '状态',
                        dataIndex: 'status',
                        width: 110,
                        render: (v: string) => <Tag color={RUN_STATUS_COLOR[v] || 'default'}>{v}</Tag>,
                      },
                      { title: '已落盘步数', dataIndex: 'step_count', align: 'right', width: 95 },
                      {
                        title: '命中原因',
                        dataIndex: 'reasons',
                        render: (arr: string[]) =>
                          arr?.length ? arr.map((r) => <Tag key={r} color="gold">{r}</Tag>) : '-',
                      },
                    ]}
                  />
                </Space>
              ) : (
                <Typography.Text type="secondary">请发起一个批量诊断任务或从左侧选择历史任务。</Typography.Text>
              )}
            </Card>
          </Col>
        </Row>
      </Space>

      <Modal
        title={`勾选候选残差单（当前数据集：${dataset}）`}
        open={pickerOpen}
        width={760}
        onCancel={() => setPickerOpen(false)}
        onOk={() => setPickerOpen(false)}
        okText={`确认已选 (${selectedOrderIds.length} 笔)`}
      >
        <Table
          size="small"
          loading={pickerLoading}
          rowKey="order_id"
          dataSource={pickerItems}
          pagination={{ pageSize: 8 }}
          rowSelection={{
            selectedRowKeys: selectedOrderIds,
            onChange: (keys) => setSelectedOrderIds(keys.map(String)),
          }}
          columns={[
            { title: '差异编号', dataIndex: 'diff_id', className: 'mono', width: 180 },
            { title: '订单号', dataIndex: 'order_id', className: 'mono', ellipsis: true },
            { title: '分层', dataIndex: 'stratum', width: 120, render: (v: string) => <Tag>{v}</Tag> },
            { title: '预匹配桶', dataIndex: 'reason', width: 150 },
          ]}
        />
      </Modal>
    </div>
  );
};

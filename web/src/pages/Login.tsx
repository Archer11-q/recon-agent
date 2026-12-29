import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AuditOutlined,
  CheckCircleFilled,
  CrownOutlined,
  LockOutlined,
  SafetyCertificateOutlined,
  TeamOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Button, Col, Form, Input, Row, Space, Tag, Typography, message } from 'antd';
import { useAppStore } from '../stores/appStore';

export const LoginPage: React.FC = () => {
  const [form] = Form.useForm();
  const [selectedRole, setSelectedRole] = useState<'finance_lead' | 'finance_ops'>('finance_lead');
  const [loading, setLoading] = useState(false);
  const { login } = useAppStore();
  const navigate = useNavigate();

  const handleSelectRole = (username: 'finance_ops' | 'finance_lead') => {
    setSelectedRole(username);
    form.setFieldsValue({ username, password: 'demo1234' });
  };

  const handleFinish = async (values: { username: string; password: string }) => {
    setLoading(true);
    try {
      await login(values.username, values.password);
      message.success('欢迎回来，正在进入 ReconPilot 财务对账中台');
      navigate('/dashboard', { replace: true });
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '登录失败，请检查后端服务是否启动');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="rp-login-shell">
      <div className="rp-login-hero">
        <div className="rp-login-mesh" />

        <div style={{ position: 'relative', zIndex: 1 }}>
          <Space size={12}>
            <div
              style={{
                width: 38,
                height: 38,
                borderRadius: 10,
                background: 'linear-gradient(135deg, #f59e0b 0%, #c26d1f 100%)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                boxShadow: '0 8px 24px rgba(217, 119, 6, 0.42)',
              }}
            >
              <AuditOutlined style={{ fontSize: 20, color: '#fff' }} />
            </div>
            <div>
              <div style={{ fontSize: 18, fontWeight: 600, letterSpacing: '-0.02em' }}>ReconPilot</div>
              <div style={{ fontSize: 12, color: '#a8a29e' }}>Treasury & Reconciliation Console</div>
            </div>
          </Space>
        </div>

        <div style={{ position: 'relative', zIndex: 1, maxWidth: 520 }}>
          <div
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 8,
              padding: '5px 12px',
              borderRadius: 6,
              background: 'rgba(217, 119, 6, 0.14)',
              border: '1px solid rgba(245, 158, 11, 0.28)',
              fontSize: 12,
              color: '#fde68a',
              marginBottom: 22,
            }}
          >
            <SafetyCertificateOutlined style={{ color: '#f59e0b' }} />
            <span>v2.0 Web Workbench · 100% 真实 Parquet / SQLite 驱动</span>
          </div>

          <h1
            style={{
              fontSize: 40,
              fontWeight: 400,
              lineHeight: 1.14,
              letterSpacing: '-0.03em',
              margin: '0 0 18px',
              color: '#fafaf9',
            }}
          >
            三账精准核对与
            <br />
            <span style={{ color: '#f59e0b', fontWeight: 500 }}>可证伪 AI 差异诊断</span>
          </h1>

          <p style={{ fontSize: 15, lineHeight: 1.65, color: '#d6d3d1', margin: '0 0 34px', fontWeight: 300 }}>
            从确定性 L1 预匹配分流，到「假设—取证—证伪」SSE 实时推演，再到 SHA-256 幂等 L3 调账审批与 SQLite
            Checkpoint 断点续跑，全链路精确到整数分。
          </p>

          <Row gutter={[14, 14]}>
            {[
              { label: 'L1 预匹配消除率', value: '96.90%', sub: '96,357 / 99,441 笔' },
              { label: 'L2 诊断 Precision', value: '98.73%', sub: 'v2 全量 3,084 笔实测' },
              { label: 'L3 动作硬断言', value: '4 / 4 PASS', sub: '幂等 · 方向 · 精度 · 回滚' },
              { label: '拔源故障演练', value: '0 崩溃', sub: '安全降级为人工弃权' },
            ].map((m) => (
              <Col span={12} key={m.label}>
                <div
                  style={{
                    background: 'rgba(255, 255, 255, 0.04)',
                    border: '1px solid rgba(255, 255, 255, 0.09)',
                    borderRadius: 10,
                    padding: '14px 16px',
                  }}
                >
                  <div style={{ fontSize: 11.5, color: '#a8a29e', marginBottom: 4 }}>{m.label}</div>
                  <div className="tnum" style={{ fontSize: 22, fontWeight: 600, letterSpacing: '-0.02em', color: '#fafaf9' }}>
                    {m.value}
                  </div>
                  <div style={{ fontSize: 11, color: '#fbbf24', marginTop: 2 }}>{m.sub}</div>
                </div>
              </Col>
            ))}
          </Row>
        </div>

        <div style={{ position: 'relative', zIndex: 1, fontSize: 12, color: '#78716c' }}>
          Olist 支付三账数据（BRL，精确整数分）· 本地单机演示环境 · 零真实资金操作
        </div>
      </div>

      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: '40px 32px',
          background: '#faf9f6',
        }}
      >
        <div
          style={{
            width: '100%',
            maxWidth: 420,
            background: '#ffffff',
            border: '1px solid var(--rp-hairline)',
            borderRadius: 14,
            padding: '32px 30px',
            boxShadow: 'var(--rp-shadow-2)',
          }}
        >
          <div style={{ marginBottom: 24 }}>
            <div style={{ fontSize: 11, fontWeight: 600, letterSpacing: '0.08em', color: '#c26d1f', marginBottom: 4 }}>
              WORKBENCH ACCESS
            </div>
            <Typography.Title level={3} style={{ margin: '0 0 6px', fontWeight: 600, letterSpacing: '-0.025em' }}>
              登录财务对账中台
            </Typography.Title>
            <Typography.Text type="secondary" style={{ fontSize: 13 }}>
              选择体验角色，表单已自动填充演示凭据
            </Typography.Text>
          </div>

          <Row gutter={12} style={{ marginBottom: 22 }}>
            <Col span={12}>
              <div
                className={`rp-role-card ${selectedRole === 'finance_lead' ? 'active' : ''}`}
                onClick={() => handleSelectRole('finance_lead')}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <CrownOutlined style={{ color: '#c26d1f', fontSize: 16 }} />
                  {selectedRole === 'finance_lead' && <CheckCircleFilled style={{ color: '#c26d1f', fontSize: 14 }} />}
                </div>
                <div style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--rp-ink)' }}>财务主管</div>
                <div className="mono" style={{ fontSize: 11, color: 'var(--rp-ink-mute)', marginBottom: 6 }}>
                  finance_lead
                </div>
                <Tag bordered={false} style={{ background: '#fef3c7', color: '#92400e', fontSize: 11 }}>
                  含 L3 审批 & 拔源
                </Tag>
              </div>
            </Col>

            <Col span={12}>
              <div
                className={`rp-role-card ${selectedRole === 'finance_ops' ? 'active' : ''}`}
                onClick={() => handleSelectRole('finance_ops')}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <TeamOutlined style={{ color: '#57534e', fontSize: 16 }} />
                  {selectedRole === 'finance_ops' && <CheckCircleFilled style={{ color: '#c26d1f', fontSize: 14 }} />}
                </div>
                <div style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--rp-ink)' }}>财务专员</div>
                <div className="mono" style={{ fontSize: 11, color: 'var(--rp-ink-mute)', marginBottom: 6 }}>
                  finance_ops
                </div>
                <Tag bordered={false} style={{ background: '#f5f5f4', color: '#44403c', fontSize: 11 }}>
                  查账 · 诊断 · 提审
                </Tag>
              </div>
            </Col>
          </Row>

          <Form
            form={form}
            layout="vertical"
            initialValues={{ username: 'finance_lead', password: 'demo1234' }}
            onFinish={handleFinish}
          >
            <Form.Item name="username" label="操作员账号" rules={[{ required: true, message: '请输入账号' }]}>
              <Input
                prefix={<UserOutlined style={{ color: '#a8a29e' }} />}
                size="large"
                placeholder="finance_lead 或 finance_ops"
              />
            </Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}>
              <Input.Password
                prefix={<LockOutlined style={{ color: '#a8a29e' }} />}
                size="large"
                placeholder="demo1234"
              />
            </Form.Item>
            <Form.Item style={{ marginTop: 22, marginBottom: 0 }}>
              <Button
                type="primary"
                htmlType="submit"
                size="large"
                block
                loading={loading}
                style={{ height: 42, fontSize: 14.5 }}
              >
                进入财务对账中台
              </Button>
            </Form.Item>
          </Form>
        </div>
      </div>
    </div>
  );
};

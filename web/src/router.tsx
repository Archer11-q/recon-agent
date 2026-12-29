import React, { useState } from 'react';
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import {
  AuditOutlined,
  BarChartOutlined,
  CheckSquareOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  DownOutlined,
  LogoutOutlined,
  PlayCircleOutlined,
  RobotOutlined,
  SwapOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Avatar, Button, Dropdown, Layout, Menu, Segmented, Space, Typography, message } from 'antd';
import type { MenuProps } from 'antd';
import { useAppStore, type DatasetMode } from './stores/appStore';
import { LoginPage } from './pages/Login';
import { DashboardPage } from './pages/Dashboard';
import { LedgersPage } from './pages/Ledgers';
import { WorkbenchPage } from './pages/Workbench';
import { ApprovalsPage } from './pages/Approvals';
import { BatchRunsPage } from './pages/BatchRuns';
import { EvaluationPage } from './pages/Evaluation';

const { Header, Sider, Content } = Layout;

const NAV_ITEMS: MenuProps['items'] = [
  { key: '/dashboard', icon: <DashboardOutlined />, label: '财务对账总览' },
  { key: '/ledgers', icon: <DatabaseOutlined />, label: '三账明细与联查' },
  { key: '/workbench', icon: <RobotOutlined />, label: '残差诊断工作台' },
  { key: '/approvals', icon: <CheckSquareOutlined />, label: '调账审批与流水' },
  { key: '/batch-runs', icon: <PlayCircleOutlined />, label: '批量诊断与续跑' },
  { key: '/evaluation', icon: <BarChartOutlined />, label: '评测与模型对照' },
];

const ROUTE_BREADCRUMB: Record<string, [string, string]> = {
  '/dashboard': ['概览', '财务对账总览'],
  '/ledgers': ['账簿', '三账明细与联查'],
  '/workbench': ['诊断', '残差诊断工作台'],
  '/approvals': ['调账', '调账审批与流水'],
  '/batch-runs': ['韧性', '批量诊断与续跑'],
  '/evaluation': ['评测', '评测与模型对照'],
};

const ShellLayout: React.FC = () => {
  const { user, dataset, setDataset, switchRole, logout } = useAppStore();
  const [collapsed, setCollapsed] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();

  if (!user) {
    return <Navigate to="/login" replace />;
  }

  const handleRoleSwitch = async (target: 'finance_ops' | 'finance_lead') => {
    try {
      await switchRole(target);
      message.success(`已切换角色：${target === 'finance_lead' ? '财务主管' : '财务专员'}`);
    } catch {
      message.error('切换角色失败');
    }
  };

  const userMenuItems: MenuProps['items'] = [
    {
      key: 'ops',
      icon: <SwapOutlined />,
      label: '切换为财务专员 (finance_ops)',
      disabled: user.role === 'finance_ops',
      onClick: () => handleRoleSwitch('finance_ops'),
    },
    {
      key: 'lead',
      icon: <SwapOutlined />,
      label: '切换为财务主管 (finance_lead)',
      disabled: user.role === 'finance_lead',
      onClick: () => handleRoleSwitch('finance_lead'),
    },
    { type: 'divider' },
    {
      key: 'logout',
      icon: <LogoutOutlined />,
      label: '退出登录',
      danger: true,
      onClick: () => {
        logout();
        navigate('/login');
      },
    },
  ];

  const [crumbGroup, crumbTitle] = ROUTE_BREADCRUMB[location.pathname] || ['中台', 'ReconPilot'];

  return (
    <Layout style={{ minHeight: '100vh', background: 'var(--rp-canvas)' }}>
      <Sider
        collapsible
        collapsed={collapsed}
        onCollapse={setCollapsed}
        width={204}
        theme="dark"
        className="rp-sider"
      >
        <div
          style={{
            height: 52,
            display: 'flex',
            alignItems: 'center',
            justifyContent: collapsed ? 'center' : 'flex-start',
            padding: collapsed ? '0' : '0 14px',
            gap: 10,
            borderBottom: '1px solid rgba(255,255,255,0.06)',
          }}
        >
          <div
            style={{
              width: 30,
              height: 30,
              borderRadius: 8,
              background: 'linear-gradient(135deg, #f59e0b 0%, #c26d1f 100%)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              boxShadow: '0 3px 10px rgba(217, 119, 6, 0.35)',
              flexShrink: 0,
            }}
          >
            <AuditOutlined style={{ fontSize: 16, color: '#ffffff' }} />
          </div>
          {!collapsed && (
            <div style={{ lineHeight: 1.2 }}>
              <div style={{ color: '#fafaf9', fontSize: 14.5, fontWeight: 600, letterSpacing: '-0.02em' }}>
                ReconPilot
              </div>
              <div style={{ color: '#a8a29e', fontSize: 10.5 }}>财务对账中台</div>
            </div>
          )}
        </div>

        <div style={{ flex: 1 }}>
          <Menu
            theme="dark"
            mode="inline"
            selectedKeys={[location.pathname]}
            items={NAV_ITEMS}
            onClick={({ key }) => navigate(key)}
          />
        </div>

        {!collapsed && (
          <div
            style={{
              padding: '14px 16px',
              borderTop: '1px solid rgba(255,255,255,0.06)',
              color: '#a8a29e',
              fontSize: 12,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
              <UserOutlined style={{ color: '#f59e0b' }} />
              <span style={{ color: '#e7e5e4', fontWeight: 500 }}>{user.username}</span>
            </div>
            <div className="mono" style={{ fontSize: 11, color: '#78716c' }}>
              Olist BRL · v2.0 Workbench
            </div>
          </div>
        )}
      </Sider>

      <Layout style={{ background: 'var(--rp-canvas)' }}>
        <Header className="rp-top-header">
          <Space size={8} style={{ whiteSpace: 'nowrap', flexShrink: 0 }}>
            <Typography.Text style={{ fontSize: 13, color: '#a8a29e' }}>{crumbGroup}</Typography.Text>
            <Typography.Text style={{ fontSize: 13, color: '#d6d3d1' }}>/</Typography.Text>
            <Typography.Text style={{ fontSize: 13.5, color: 'var(--rp-ink)', fontWeight: 600 }}>
              {crumbTitle}
            </Typography.Text>
          </Space>

          <Space size={14} style={{ whiteSpace: 'nowrap', flexShrink: 0 }}>
            <Segmented
              className="rp-dataset-switch"
              size="small"
              value={dataset}
              onChange={(val) => {
                setDataset(val as DatasetMode);
                message.info(`已切换至 ${val === 'injected' ? '注入演练集 (data/injected)' : '基线集 (data/)'}`);
              }}
              options={[
                { label: '注入演练集', value: 'injected' },
                { label: '基线集', value: 'baseline' },
              ]}
            />

            <Dropdown menu={{ items: userMenuItems }} placement="bottomRight">
              <Button
                type="text"
                style={{
                  height: 36,
                  paddingInline: 10,
                  borderRadius: 999,
                  background: '#faf9f6',
                  border: '1px solid var(--rp-hairline)',
                }}
              >
                <Space size={8}>
                  <Avatar
                    size={24}
                    icon={<UserOutlined />}
                    style={{
                      background: user.role === 'finance_lead' ? '#d97706' : '#57534e',
                      flexShrink: 0,
                    }}
                  />
                  <span style={{ fontSize: 13, color: 'var(--rp-ink)', fontWeight: 500 }}>
                    {user.username} · {user.display_name}
                  </span>
                  <DownOutlined style={{ fontSize: 10, color: '#78716c' }} />
                </Space>
              </Button>
            </Dropdown>
          </Space>
        </Header>

        <Content style={{ padding: '14px 22px', maxWidth: 1440, width: '100%', margin: '0 auto' }}>
          <Routes>
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/ledgers" element={<LedgersPage />} />
            <Route path="/workbench" element={<WorkbenchPage />} />
            <Route path="/approvals" element={<ApprovalsPage />} />
            <Route path="/batch-runs" element={<BatchRunsPage />} />
            <Route path="/evaluation" element={<EvaluationPage />} />
            <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Routes>
        </Content>
      </Layout>
    </Layout>
  );
};

export const AppRouter: React.FC = () => {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/*" element={<ShellLayout />} />
    </Routes>
  );
};

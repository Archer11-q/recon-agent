import React from 'react';
import ReactDOM from 'react-dom/client';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { BrowserRouter } from 'react-router-dom';
import { AppProvider } from './stores/appStore';
import { AppRouter } from './router';
import './styles.css';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: '#c26d1f',
          colorInfo: '#c26d1f',
          colorSuccess: '#059669',
          colorWarning: '#d97706',
          colorError: '#b91c1c',
          colorLink: '#b45309',
          colorLinkHover: '#92400e',
          colorTextBase: '#1c1917',
          colorTextSecondary: '#44403c',
          colorBorder: '#e7e5e0',
          colorBorderSecondary: '#f0eee9',
          colorBgLayout: '#f7f6f3',
          colorBgContainer: '#ffffff',
          borderRadius: 8,
          borderRadiusLG: 12,
          fontFamily:
            "'Inter', -apple-system, BlinkMacSystemFont, 'SF Pro Display', 'PingFang SC', 'Microsoft YaHei', sans-serif",
          fontSize: 13.5,
        },
        components: {
          Button: {
            borderRadius: 8,
            borderRadiusSM: 6,
            borderRadiusLG: 8,
            controlHeight: 36,
            controlHeightSM: 28,
            paddingInline: 16,
          },
          Input: {
            borderRadius: 8,
            activeBorderColor: '#c26d1f',
            hoverBorderColor: '#d97706',
          },
          Select: {
            borderRadius: 8,
          },
          Tabs: {
            inkBarColor: '#c26d1f',
            itemSelectedColor: '#c26d1f',
            itemHoverColor: '#d97706',
          },
        },
      }}
    >
      <AppProvider>
        <BrowserRouter>
          <AppRouter />
        </BrowserRouter>
      </AppProvider>
    </ConfigProvider>
  </React.StrictMode>,
);

import pandas as pd
import tushare as ts

with open('tushare_token.txt','r') as f:
    token = f.read()
    print("token:", token)
    # 初始化（需注册获取 token）

    ts.set_token(token)
    
pro = ts.pro_api()

# 1. 获取股票基础信息（股票代码、名称、上市日期、市场等）
stock_basic = pro.stock_basic(exchange='', list_status='L', 
                               fields='ts_code,symbol,name,area,industry,market,list_date')

# 2. 获取最新市值和估值数据（需一定积分权限）
daily_basic = pro.daily_basic(trade_date='20260402', 
                              fields='ts_code,total_mv,circ_mv,pe,pb')

# 3. 合并数据
stock_info = pd.merge(stock_basic, daily_basic, on='ts_code', how='left')
stock_info['ts_code'] = stock_info['ts_code'].str[:6]  # 统一代码格式

# 4. 保存为映射文件（与扫描脚本共用）
stock_info.to_csv('stock_basics.csv', index=False, encoding='utf-8-sig')
print(f"已获取 {len(stock_info)} 只股票的基础信息")
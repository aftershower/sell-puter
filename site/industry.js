// Yahoo's industry names in Chinese, for the tag beside each ticker. Unknown ones show as Yahoo writes them.
const INDUSTRY_ZH = {
  // 科技
  "Semiconductors": "半导体", "Semiconductor Equipment & Materials": "半导体设备", "Software - Application": "应用软件",
  "Software - Infrastructure": "基础软件", "Information Technology Services": "IT 服务", "Computer Hardware": "电脑硬件/存储",
  "Communication Equipment": "通信设备", "Electronic Components": "电子元件", "Consumer Electronics": "消费电子",
  "Scientific & Technical Instruments": "科学仪器", "Electronics & Computer Distribution": "电子分销", "Solar": "太阳能",
  // 通信、媒体
  "Internet Content & Information": "互联网平台", "Telecom Services": "电信", "Entertainment": "娱乐", "Advertising Agencies": "广告",
  "Electronic Gaming & Multimedia": "游戏", "Broadcasting": "广播电视", "Publishing": "出版",
  // 金融
  "Capital Markets": "券商/资本市场", "Financial Data & Stock Exchanges": "交易所/金融数据", "Asset Management": "资产管理",
  "Banks - Diversified": "大型银行", "Banks - Regional": "地区银行", "Credit Services": "信贷/支付", "Mortgage Finance": "房贷金融",
  "Insurance - Life": "人寿保险", "Insurance - Property & Casualty": "财产保险", "Insurance - Diversified": "综合保险",
  "Insurance - Specialty": "专业保险", "Insurance - Reinsurance": "再保险", "Insurance Brokers": "保险经纪",
  "Financial Conglomerates": "综合金融", "Shell Companies": "空壳公司",
  // 消费
  "Internet Retail": "电商", "Auto Manufacturers": "整车", "Auto Parts": "汽车零部件", "Auto & Truck Dealerships": "汽车经销",
  "Recreational Vehicles": "房车/休闲车", "Apparel Retail": "服装零售", "Apparel Manufacturing": "服装制造", "Footwear & Accessories": "鞋类配饰",
  "Luxury Goods": "奢侈品", "Specialty Retail": "专业零售", "Home Improvement Retail": "家居建材零售", "Department Stores": "百货",
  "Discount Stores": "折扣零售", "Grocery Stores": "超市", "Restaurants": "餐饮", "Travel Services": "旅游服务", "Lodging": "酒店",
  "Resorts & Casinos": "度假村/赌场", "Gambling": "博彩", "Leisure": "休闲", "Personal Services": "个人服务",
  "Residential Construction": "住宅建筑", "Furnishings, Fixtures & Appliances": "家具家电", "Packaging & Containers": "包装",
  "Textile Manufacturing": "纺织", "Packaged Foods": "包装食品", "Confectioners": "糖果", "Farm Products": "农产品", "Food Distribution": "食品分销",
  "Beverages - Non-Alcoholic": "软饮料", "Beverages - Brewers": "啤酒", "Beverages - Wineries & Distilleries": "葡萄酒/烈酒",
  "Household & Personal Products": "日化", "Tobacco": "烟草", "Education & Training Services": "教育",
  // 医疗
  "Biotechnology": "生物科技", "Drug Manufacturers - General": "大型药企", "Drug Manufacturers - Specialty & Generic": "专科/仿制药",
  "Medical Devices": "医疗器械", "Medical Instruments & Supplies": "医疗耗材", "Medical Distribution": "医药分销", "Medical Care Facilities": "医疗机构",
  "Diagnostics & Research": "诊断/研究", "Healthcare Plans": "医疗保险", "Health Information Services": "医疗信息", "Pharmaceutical Retailers": "药店",
  // 工业
  "Aerospace & Defense": "航天军工", "Airlines": "航空", "Airports & Air Services": "机场", "Railroads": "铁路", "Trucking": "卡车运输",
  "Marine Shipping": "海运", "Integrated Freight & Logistics": "物流", "Engineering & Construction": "工程建设",
  "Specialty Industrial Machinery": "工业机械", "Farm & Heavy Construction Machinery": "重型机械", "Electrical Equipment & Parts": "电气设备",
  "Building Products & Equipment": "建筑产品", "Building Materials": "建材", "Tools & Accessories": "工具", "Metal Fabrication": "金属加工",
  "Industrial Distribution": "工业分销", "Rental & Leasing Services": "租赁", "Specialty Business Services": "商业服务", "Business Equipment & Supplies": "办公设备",
  "Consulting Services": "咨询", "Staffing & Employment Services": "人力资源", "Security & Protection Services": "安防", "Waste Management": "垃圾处理",
  "Pollution & Treatment Controls": "环保治理", "Infrastructure Operations": "基建运营", "Conglomerates": "综合企业",
  // 能源、材料
  "Oil & Gas E&P": "油气开采", "Oil & Gas Integrated": "综合油气", "Oil & Gas Midstream": "油气管道", "Oil & Gas Equipment & Services": "油服",
  "Oil & Gas Refining & Marketing": "炼油", "Oil & Gas Drilling": "油气钻井", "Thermal Coal": "动力煤", "Coking Coal": "焦煤", "Uranium": "铀",
  "Gold": "黄金", "Silver": "白银", "Copper": "铜", "Steel": "钢铁", "Aluminum": "铝", "Other Precious Metals & Mining": "其他贵金属",
  "Other Industrial Metals & Mining": "工业金属", "Chemicals": "化工", "Specialty Chemicals": "特种化工", "Agricultural Inputs": "农资",
  "Lumber & Wood Production": "木材", "Paper & Paper Products": "造纸",
  // 公用事业、地产
  "Utilities - Regulated Electric": "电力", "Utilities - Regulated Gas": "燃气", "Utilities - Regulated Water": "水务", "Utilities - Diversified": "综合公用事业",
  "Utilities - Renewable": "可再生能源", "Utilities - Independent Power Producers": "独立发电", "Real Estate Services": "地产服务",
  "Real Estate - Development": "地产开发", "Real Estate - Diversified": "综合地产", "REIT - Office": "办公楼 REIT", "REIT - Retail": "零售 REIT",
  "REIT - Residential": "住宅 REIT", "REIT - Industrial": "工业 REIT", "REIT - Healthcare Facilities": "医疗 REIT", "REIT - Hotel & Motel": "酒店 REIT",
  "REIT - Specialty": "专业 REIT", "REIT - Diversified": "综合 REIT", "REIT - Mortgage": "房贷 REIT",
};

// text for a candidate or a past recommendation; funds have no industry
const industryZh = (c) => c.not_equity ? "ETF" : INDUSTRY_ZH[c.industry] || c.industry || "";

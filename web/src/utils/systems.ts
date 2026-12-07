export interface SystemConfig {
  id: string
  name: string
  namespace: string
  flowId: string
  webhookKey: string
  configTable: string
  emailField: string
  passwordField: string
  iconName: 'database' | 'activity'
  description: string
}

export const SYSTEMS: Record<string, SystemConfig> = {
  gigatech: {
    id: 'gigatech',
    name: 'Giga Tech',
    namespace: 'gigatech.automacoes',
    flowId: 'gigatech_to_supabase',
    webhookKey: 'GIGATECH_EXTRACT_KEY',
    configTable: 'gigatech_clientes_config',
    emailField: 'email_login_giga',
    passwordField: 'senha_login_giga',
    iconName: 'database',
    description: 'Automação de Relatórios de Vendas, Estoque e Vendedores no ERP Giga Tech.'
  },
  clinicorp: {
    id: 'clinicorp',
    name: 'Clinicorp',
    namespace: 'clinicorp.automacoes',
    flowId: 'clinicorp_api_to_supabase',
    webhookKey: 'CLINICORP_API_EXTRACT_KEY',
    configTable: 'clinicorp_clientes_config',
    emailField: 'email_login_clinicorp',
    passwordField: 'senha_login_clinicorp',
    iconName: 'activity',
    description: 'Automação Odontológica: Faturamento por Profissional, Orçamentos e Consultas.'
  },
  phibo: {
    id: 'phibo',
    name: 'PHIBO',
    namespace: 'phibo.automacoes',
    flowId: 'phibo_to_supabase',
    webhookKey: 'PHIBO_EXTRACT_KEY',
    configTable: 'phibo_clientes_config',
    emailField: 'email_login_phibo',
    passwordField: 'senha_login_phibo',
    iconName: 'database',
    description: 'Automação de Vendas e Giro de Estoque no ERP PHIBO.'
  },
  oficina: {
    id: 'oficina',
    name: 'Oficina Inteligente',
    namespace: 'oficina.automacoes',
    flowId: 'oficina_to_supabase',
    webhookKey: 'OFICINA_EXTRACT_KEY',
    configTable: 'oficina_clientes_config',
    emailField: 'email_login_oficina',
    passwordField: 'senha_login_oficina',
    iconName: 'database',
    description: 'Automação de Ordens de Serviço e Peças/Serviços no portal Oficina Inteligente.'
  },
  pcnet: {
    id: 'pcnet',
    name: 'PCNET WEB',
    namespace: 'pcnet.automacoes',
    flowId: 'pcnet_to_supabase',
    webhookKey: 'PCNET_EXTRACT_KEY',
    configTable: 'pcnet_clientes_config',
    emailField: 'email_login_pcnet',
    passwordField: 'senha_login_pcnet',
    iconName: 'database',
    description: 'Automação de Vendas, Produtos, Estoque e Entradas no portal PCNET WEB (3A Frios).'
  }
}

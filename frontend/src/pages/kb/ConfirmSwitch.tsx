import { Popconfirm, Switch } from 'antd'

type ConfirmSwitchProps = {
  name: string
  checked: boolean
  disabled?: boolean
  description: string
  onConfirm: (enabled: boolean) => Promise<void>
}

/** 直接写入的列表开关保持服务端状态。表单内开关仍随表单保存。 */
export function ConfirmSwitch({ name, checked, disabled, description, onConfirm }: ConfirmSwitchProps) {
  const action = checked ? '停用' : '启用'
  return (
    <Popconfirm disabled={disabled} title={action + '「' + name + '」？'} description={description}
      okText={'确认' + action} cancelText="取消" okButtonProps={{danger:checked}}
      onConfirm={() => onConfirm(!checked)}>
      <Switch aria-label={action + name} size="small" checked={checked} disabled={disabled} />
    </Popconfirm>
  )
}

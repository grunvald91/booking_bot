export const makePreview = () => ({
 business_id:17,timezone:"Europe/Moscow",expires_at:Math.floor(Date.now()/1000)+600,operation_ref:"opaque_ref_123",
 business_name:"Салон",contact_key:"m:3",client_name:"Марина",phone_hint:"•••• 1234",service_id:4,
 service_name:"Стрижка",resource_id:5,resource_name:"Алексей",day:"2026-12-05",time:"12:00",duration_minutes:60,price:1500
});
export const makeVisit = () => ({
 booking_id:9,client_name:"Марина",service_id:4,service_name:"Стрижка",resource_id:5,resource_name:"Алексей",
 day:"2026-12-05",time:"12:00",duration_minutes:60,status:"confirmed",version:1
});
export const makeCases=()=>{
 const {business_id,timezone,expires_at,operation_ref}=makePreview();
 const base={business_id,timezone,expires_at,operation_ref};
 const old=makeVisit();
 return [
 ["prepare_booking",makePreview(),"created"],
 ["prepare_reschedule",{...base,old,new:{booking_id:9,resource_id:6,resource_name:"Иван",day:"2026-12-06",time:"14:00"}},"moved"],
 ["prepare_cancellation",{...base,old,new_status:"cancelled"},"cancelled"],
 ["prepare_service_change",{...base,old:{...old,price:1500,estimated_price:1500},new:{booking_id:9,service_id:8,service_name:"Массаж",duration_minutes:30,price:900}},"service_changed"]
 ];
};

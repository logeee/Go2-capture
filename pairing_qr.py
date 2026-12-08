"""QR SVG from the preinstalled ReportLab MIT QR encoder; no network or scripts."""
from vendor_qrencoder import QRCode,QRErrorCorrectLevel

def svg(value):
    if not isinstance(value,str) or len(value)>256:raise ValueError('Invalid pairing link')
    qr=QRCode(None,QRErrorCorrectLevel.M);qr.addData(value);qr.make();n=qr.getModuleCount()
    cells=''.join('M%d %dh1v1h-1z'%(x+4,y+4) for y in range(n) for x in range(n) if qr.isDark(y,x))
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" role="img" aria-label="90秒一次性手机配对码"><rect width="100%%" height="100%%" fill="white"/><path d="%s" fill="black"/></svg>'%(n+8,n+8,cells)

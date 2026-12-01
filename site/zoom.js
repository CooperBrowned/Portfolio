// Click a figure image to see it full size, uncropped. Click anywhere or press Esc to close.
(function () {
  var imgs = document.querySelectorAll('.figrow img');
  if (!imgs.length || !window.HTMLDialogElement) return;
  var box = document.createElement('dialog');
  box.className = 'zoom';
  box.innerHTML = '<img alt=""><p></p>';
  document.body.appendChild(box);
  var big = box.querySelector('img'), cap = box.querySelector('p');
  box.addEventListener('click', function () { box.close(); });
  box.addEventListener('close', function () { big.removeAttribute('src'); });
  imgs.forEach(function (im) {
    im.classList.add('zoomable');
    im.addEventListener('click', function () {
      big.src = im.currentSrc || im.src;
      big.alt = im.alt;
      var fc = im.closest('figure') && im.closest('figure').querySelector('figcaption');
      cap.textContent = fc ? fc.textContent : '';
      box.showModal();
    });
  });
})();
